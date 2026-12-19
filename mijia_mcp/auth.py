"""Authentication lifecycle: load cached credentials, refresh tokens and
run the Mi Home QR-code login flow in a background thread.
"""

from __future__ import annotations

import base64
import html
import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import qrcode
from mijiaAPI import LoginError, mijiaAPI

from .config import Config


class AuthRequired(RuntimeError):
    """Raised when no usable credentials are available."""


def _iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _ms_to_iso(value: Any) -> Optional[str]:
    try:
        return (
            datetime.fromtimestamp(float(value) / 1000.0)
            .astimezone()
            .isoformat(timespec="seconds")
        )
    except Exception:
        return None


class AuthManager:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.auth_path: Path = cfg.auth_path
        self.state_dir: Path = cfg.state_dir
        self._lock = threading.RLock()
        self._api: Optional[mijiaAPI] = None
        self._login_thread: Optional[threading.Thread] = None
        self._login_status: dict[str, Any] = {"status": "idle"}
        self._pending_api: Optional[mijiaAPI] = None

    # ------------------------------------------------------------------ api
    def ensure_api(self) -> mijiaAPI:
        with self._lock:
            if self._api is None:
                if not self.auth_path.exists():
                    raise AuthRequired(
                        f"未找到认证文件 {self.auth_path}；请先调用 login 工具用米家 App 扫码登录"
                    )
                try:
                    self._api = mijiaAPI(str(self.auth_path))
                except Exception as exc:
                    raise AuthRequired(
                        f"加载认证文件失败: {exc}；请调用 login 工具重新扫码登录"
                    ) from exc
            return self._api

    def auth_status(self) -> dict:
        status: dict[str, Any] = {
            "auth_path": str(self.auth_path),
            "has_auth_file": self.auth_path.exists(),
        }
        if self.auth_path.exists():
            try:
                with self.auth_path.open("r", encoding="utf-8") as fh:
                    auth_data = json.load(fh)
                status["saved_at"] = _ms_to_iso(auth_data.get("saveTime"))
                status["expires_at"] = _ms_to_iso(auth_data.get("expireTime"))
                status["has_pass_token"] = bool(auth_data.get("passToken"))
            except Exception as exc:
                status["auth_file_error"] = str(exc)

        try:
            api = self.ensure_api()
        except AuthRequired as exc:
            status["available"] = False
            status["hint"] = str(exc)
            status["login"] = dict(self._login_status)
            return status

        available = bool(api.available)
        if not available:
            try:
                api._refresh_token()
                status["refreshed"] = True
                available = bool(api.available)
            except Exception as exc:
                status["refresh_error"] = str(exc)
        status["available"] = available
        if not available:
            status["hint"] = "凭证已失效，请调用 login 工具重新扫码登录"
        status["login"] = dict(self._login_status)
        return status

    # ---------------------------------------------------------------- login
    def login_start(self) -> dict:
        with self._lock:
            if self._login_thread is not None and self._login_thread.is_alive():
                return {
                    "status": "pending",
                    "message": "登录已在进行中：请扫描之前生成的二维码，然后调用 login_status 查询结果",
                    **self._login_artifacts(),
                }

            self.state_dir.mkdir(parents=True, exist_ok=True)
            self.auth_path.parent.mkdir(parents=True, exist_ok=True)

            # Try to reuse/refresh existing credentials before asking for a QR scan.
            if self.auth_path.exists():
                try:
                    existing = mijiaAPI(str(self.auth_path))
                    if existing.available:
                        self._api = existing
                        return {
                            "status": "already_authenticated",
                            "message": "凭证仍然有效，无需重新登录",
                        }
                    existing._refresh_token()
                    if existing.available:
                        self._api = existing
                        return {
                            "status": "refreshed",
                            "message": "Token 刷新成功，无需重新登录",
                        }
                except Exception:
                    pass

            new_api = mijiaAPI(str(self.auth_path))
            try:
                login_data = new_api._get_qr_login_data()
            except Exception as exc:
                raise AuthRequired(f"获取米家登录二维码失败: {exc}") from exc

            if login_data.get("refreshed"):
                self._api = new_api
                return {"status": "refreshed", "message": "Token 刷新成功，无需重新登录"}

            login_url = login_data.get("loginUrl") or login_data.get("qr")
            if not login_url:
                raise AuthRequired("小米登录接口未返回二维码链接，请稍后重试")

            artifacts = self._write_qr(login_url, login_data.get("qr"))
            self._pending_api = new_api
            self._login_status = {
                "status": "pending",
                "message": "等待扫码（二维码约 2 分钟内有效）",
                "started_at": _iso_now(),
                "qr_image": artifacts["qr_image"],
                "qr_page": artifacts["qr_page"],
                "qr_image_url": artifacts["qr_image_url"],
            }
            self._login_thread = threading.Thread(
                target=self._complete_login,
                args=(new_api, login_data),
                daemon=True,
                name="mijia-qr-login",
            )
            self._login_thread.start()
            return {
                "status": "pending",
                "message": (
                    "二维码已生成：请在 2 分钟内用米家 App 扫描。"
                    "可把 qr_image 发给用户，或让用户打开 qr_page；"
                    "扫码后调用 login_status 查询结果"
                ),
                **artifacts,
            }

    def login_status(self) -> dict:
        with self._lock:
            return dict(self._login_status)

    def _login_artifacts(self) -> dict:
        png_path = self.state_dir / "qr.png"
        page_path = self.state_dir / "qr.html"
        return {
            "qr_image": str(png_path) if png_path.exists() else "",
            "qr_page": str(page_path) if page_path.exists() else "",
        }

    def _write_qr(self, login_url: str, image_url: Optional[str]) -> dict:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        png_path = self.state_dir / "qr.png"
        page_path = self.state_dir / "qr.html"

        qr = qrcode.QRCode(border=2, box_size=8)
        qr.add_data(login_url)
        qr.make(fit=True)
        image = qr.make_image(fill_color="black", back_color="white")
        image.save(png_path)
        try:
            os.chmod(png_path, 0o600)
        except OSError:
            pass

        encoded = base64.b64encode(png_path.read_bytes()).decode("ascii")
        escaped_url = html.escape(login_url, quote=True)
        page_html = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <title>米家扫码登录</title>
  <style>
    body {{ font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif;
           background: #f6f7f9; color: #222; margin: 0; padding: 40px 16px; }}
    main {{ max-width: 420px; margin: 0 auto; background: #fff; border-radius: 12px;
            padding: 28px; text-align: center; box-shadow: 0 4px 24px rgba(0,0,0,.08); }}
    img {{ width: 280px; height: 280px; display: block; margin: 0 auto 16px; }}
    p {{ line-height: 1.7; font-size: 15px; }}
    code {{ font-size: 12px; word-break: break-all; color: #555; }}
  </style>
</head>
<body>
  <main>
    <h2>米家 App 扫码登录</h2>
    <img src="data:image/png;base64,{encoded}" alt="登录二维码">
    <p>打开米家 App → 右上角扫描图标 → 扫描上方二维码。<br>二维码约 2 分钟内有效，扫码后回到 Agent 查询登录结果。</p>
    <p><code>{escaped_url}</code></p>
  </main>
</body>
</html>
"""
        page_path.write_text(page_html, encoding="utf-8")
        return {
            "qr_image": str(png_path),
            "qr_page": str(page_path),
            "qr_image_url": image_url or "",
            "login_url": login_url,
            "expires_in_seconds": 120,
        }

    def _complete_login(self, api: mijiaAPI, login_data: dict) -> None:
        try:
            api._complete_qr_login(login_data)
            try:
                os.chmod(self.auth_path, 0o600)
            except OSError:
                pass
            with self._lock:
                self._api = api
                self._pending_api = None
                self._login_status = {
                    "status": "success",
                    "message": "登录成功，凭证已保存，可继续调用其他工具",
                    "finished_at": _iso_now(),
                }
        except LoginError as exc:
            with self._lock:
                self._pending_api = None
                self._login_status = {
                    "status": "error",
                    "message": f"登录失败: {exc}",
                    "finished_at": _iso_now(),
                }
        except Exception as exc:
            with self._lock:
                self._pending_api = None
                self._login_status = {
                    "status": "error",
                    "message": f"登录失败: {type(exc).__name__}: {exc}",
                    "finished_at": _iso_now(),
                }
