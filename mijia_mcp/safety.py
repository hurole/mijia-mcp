"""Control safety gate: read-only default, allow/deny lists, dangerous-device
protection and an append-only audit log.
"""

from __future__ import annotations

import fnmatch
import json
import re
import threading
from datetime import datetime
from pathlib import Path

from .config import Config
from .errors import MijiaMCPError

# Dangerous capability keywords. English tokens are matched against model /
# category / spec_type; Chinese keywords against the user-facing device name.
_DANGEROUS_EN_TOKENS = {
    "lock",
    "locks",
    "camera",
    "valve",
    "gas",
    "safe",
    "doorbell",
    "gate_lock",
}
_DANGEROUS_ZH_WORDS = (
    "门锁",
    "智能锁",
    "摄像头",
    "摄像",
    "监控",
    "燃气",
    "水阀",
    "阀门",
    "保险箱",
)

# Actions that can reach arbitrary devices through a speaker and are therefore
# never exposed.
_BLOCKED_ACTIONS = {"execute_text_directive", "execute-text-directive"}


class SafetyBlocked(MijiaMCPError):
    """Raised when a write operation is denied by the safety gate."""


def _norm_token(value: str) -> str:
    return value.strip().lower().replace("-", "_")


def is_dangerous(device: dict) -> bool:
    en_text = " ".join(
        str(device.get(key, "") or "") for key in ("model", "category", "spec_type")
    ).lower()
    tokens = {token for token in re.split(r"[^a-z0-9_]+", en_text) if token}
    if tokens & _DANGEROUS_EN_TOKENS:
        return True
    name = str(device.get("name", "") or "")
    return any(word in name for word in _DANGEROUS_ZH_WORDS)


def _has_glob(pattern: str) -> bool:
    return any(ch in pattern for ch in "*?[")


class Safety:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self._audit_lock = threading.Lock()

    # ------------------------------------------------------------------ audit
    def _append_audit(
        self,
        action: str,
        device: dict | None,
        detail: str,
        allowed: bool,
        reason: str = "",
        result: str = "",
    ) -> None:
        entry = {
            "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
            "action": action,
            "allowed": allowed,
            "detail": detail,
        }
        if device:
            entry["device"] = {
                "name": device.get("name", ""),
                "did": device.get("did", ""),
                "room": device.get("room", ""),
                "home": device.get("home_name", device.get("home", "")),
                "model": device.get("model", ""),
            }
        if reason:
            entry["reason"] = reason
        if result:
            entry["result"] = result
        path = Path(self.cfg.audit_log)  # type: ignore[arg-type]
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(entry, ensure_ascii=False) + "\n"
            with self._audit_lock, path.open("a", encoding="utf-8") as fh:
                fh.write(line)
        except OSError:
            # Audit logging must never break device control.
            pass

    def audit(
        self,
        action: str,
        device: dict | None,
        detail: str,
        result: str = "ok",
    ) -> None:
        self._append_audit(action, device, detail, True, result=result)

    # ----------------------------------------------------------------- checks
    @staticmethod
    def _targets(device: dict) -> list[str]:
        name = str(device.get("name", "") or "")
        room = str(device.get("room", "") or "")
        home = str(device.get("home_name", device.get("home", "")) or "")
        values = [
            name,
            str(device.get("did", "") or ""),
            str(device.get("model", "") or ""),
            str(device.get("category", "") or ""),
            room,
            f"{room}{name}",
            f"{room}/{name}",
            f"{home}/{room}/{name}",
        ]
        return [value.strip().lower() for value in values if value and value.strip()]

    @staticmethod
    def _match(patterns: list[str], targets: list[str]) -> str | None:
        for pattern in patterns:
            p = pattern.strip().lower()
            if not p:
                continue
            for target in targets:
                if fnmatch.fnmatchcase(target, p):
                    return pattern
        return None

    def _check_device(self, device: dict) -> str | None:
        control = self.cfg.control
        if not control.enabled:
            return (
                "控制功能未开启：请在 config.toml 的 [control] 中设置 enabled = true，"
                "然后重启 MCP 服务"
            )
        targets = self._targets(device)
        hit = self._match(control.deny, targets)
        if hit:
            return f"设备被黑名单规则拦截: {hit!r}"
        if is_dangerous(device):
            if not control.allow_dangerous:
                exact_allows = [
                    item for item in control.allow if item.strip() and not _has_glob(item)
                ]
                exact_targets = {
                    str(device.get("did", "") or "").strip().lower(),
                    str(device.get("name", "") or "").strip().lower(),
                }
                matched = any(item.strip().lower() in exact_targets for item in exact_allows)
                if not matched:
                    return (
                        "危险设备（锁/摄像头/燃气阀/水阀/保险箱）：需要在 allow 中写入精确设备名"
                        "或 did 才能放行，或将 allow_dangerous 设为 true"
                    )
                return None
        if control.allow:
            hit = self._match(control.allow, targets)
            if not hit:
                return f"设备不在白名单内（当前 allow={control.allow}）"
        return None

    def authorize(
        self,
        action: str,
        device: dict,
        detail: str = "",
        action_name: str | None = None,
    ) -> None:
        """Authorize a write to ``device``; raises SafetyBlocked on denial."""
        reason = self._check_device(device)
        if reason:
            self._append_audit(action, device, detail, False, reason=reason)
            raise SafetyBlocked(reason)
        if action == "run_action" and action_name:
            normalized = _norm_token(action_name)
            if normalized in _BLOCKED_ACTIONS:
                reason = "出于安全考虑，未开放该动作（可通过小爱语音触达全屋设备）"
                self._append_audit(action, device, detail, False, reason=reason)
                raise SafetyBlocked(reason)

    def authorize_scene(self, scene: dict, detail: str = "") -> None:
        control = self.cfg.control
        pseudo = {
            "name": scene.get("name", ""),
            "did": scene.get("scene_id", ""),
            "category": "scene",
            "home_name": scene.get("home_name", ""),
        }
        if not control.enabled:
            reason = (
                "控制功能未开启：请在 config.toml 的 [control] 中设置 enabled = true，"
                "然后重启 MCP 服务"
            )
            self._append_audit("run_scene", pseudo, detail, False, reason=reason)
            raise SafetyBlocked(reason)
        if not control.allow_scenes:
            reason = "执行场景已禁用（[control] allow_scenes = false）"
            self._append_audit("run_scene", pseudo, detail, False, reason=reason)
            raise SafetyBlocked(reason)
