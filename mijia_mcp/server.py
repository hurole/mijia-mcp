#!/usr/bin/env python3
"""mijia-mcp: 米家智能家居 MCP 服务（FastMCP + mijiaAPI，stdio 传输）。

日志只写 stderr，stdout 仅用于 MCP 协议通信。
"""

from __future__ import annotations

import logging
import sys
import threading
from typing import Any, Optional, Union

from fastmcp import FastMCP

from mijiaAPI import APIError, LoginError

from . import config as config_module
from .auth import AuthManager, AuthRequired
from .control import (
    SpecRepository,
    build_snapshot,
    control_device_impl,
    get_device_capabilities_impl,
    get_device_status_impl,
    run_action_impl,
    run_scene_impl,
    set_property_impl,
)
from .devices import CatalogStore, DeviceLookupError
from .errors import MijiaMCPError
from .safety import Safety, SafetyBlocked

logger = logging.getLogger("mijia-mcp")

INSTRUCTIONS = """米家（Mi Home）智能家居控制服务。使用步骤：
1. 认证：若工具返回认证过期/未登录，调用 login 获取二维码（返回 qr_image / qr_page），让用户用米家 App 扫码，然后轮询 login_status。
2. 了解设备：list_homes / list_devices / list_scenes；get_home_snapshot 一次调用看全屋状态；get_device_status / get_device_capabilities 看单个设备的属性、取值和动作。
3. 控制：control_device 一次调用可同时设置 power/brightness/color_temperature/target_temperature/mode/fan_level/cover_position；高级需求用 set_property / run_action；场景用 run_scene。
4. 安全：控制功能默认关闭，需要在 ~/.config/mijia-mcp/config.toml 的 [control] 中设置 enabled = true 并重启服务；锁、摄像头、燃气阀、水阀等危险设备默认拦截。
5. 所有工具返回 JSON 对象；ok=false 时阅读 error 提示，如实告知用户，不要自动重试写操作。设备控制返回 code=1 时仅表示网关已接收，需回读相关状态再确认是否执行。"""

mcp = FastMCP("mijia-mcp", instructions=INSTRUCTIONS)


class AppContext:
    def __init__(self) -> None:
        self.cfg = config_module.load_config()
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.auth = AuthManager(self.cfg)
        self.catalog_store = CatalogStore(self.cfg)
        self.specs = SpecRepository(self.cfg.state_dir / "specs")
        self.safety = Safety(self.cfg)


_ctx: Optional[AppContext] = None
_ctx_lock = threading.Lock()


def ctx() -> AppContext:
    global _ctx
    if _ctx is None:
        with _ctx_lock:
            if _ctx is None:
                _ctx = AppContext()
    return _ctx


def _run(fn) -> dict[str, Any]:
    """Run a tool body with uniform error-to-JSON conversion and API locking."""
    try:
        c = ctx()
        with c.lock:
            return fn(c)
    except AuthRequired as exc:
        return {
            "ok": False,
            "error": str(exc),
            "hint": "调用 login 工具后用 login_status 查询扫码结果",
        }
    except LoginError as exc:
        return {
            "ok": False,
            "error": f"米家认证失败或已过期: {exc}",
            "hint": "调用 login 工具重新扫码登录",
        }
    except SafetyBlocked as exc:
        return {"ok": False, "error": str(exc), "blocked": True}
    except DeviceLookupError as exc:
        return {"ok": False, "error": str(exc)}
    except APIError as exc:
        return {"ok": False, "error": f"米家接口错误: {exc}"}
    except MijiaMCPError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:  # last resort: never crash the MCP connection
        logger.exception("unexpected tool error")
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


# =============================================================== auth tools
@mcp.tool(annotations={"readOnlyHint": True})
def auth_status() -> dict[str, Any]:
    """查看米家认证状态（凭证文件路径、是否存在、是否仍然可用、上一次扫码进度）。

    只读操作。如果 available=false 且提示凭证过期，请调用 login。
    """
    return _run(lambda c: {"ok": True, **c.auth.auth_status()})


@mcp.tool(annotations={"readOnlyHint": False})
def login() -> dict[str, Any]:
    """发起米家 App 扫码登录（二维码登录，无需用户名密码）。

    调用后返回二维码图片路径 qr_image 与可打开的 qr_page，请让用户用米家 App
    扫描（二维码约 2 分钟有效），然后调用 login_status 查询结果。
    已有有效凭证时会自动复用或刷新 token，不会要求重复扫码。
    """
    return _run(lambda c: {"ok": True, **c.auth.login_start()})


@mcp.tool(annotations={"readOnlyHint": True})
def login_status() -> dict[str, Any]:
    """查询 login 工具发起的扫码登录结果。

    status: idle（尚未发起）/ pending（等待扫码）/ success（成功）/ error（失败）。
    """
    return _run(lambda c: {"ok": True, **c.auth.login_status()})


# =============================================================== read tools
@mcp.tool(annotations={"readOnlyHint": True})
def list_homes() -> dict[str, Any]:
    """列出米家账号下的家庭和房间（含房间名称、设备数量）。"""
    def _do(c: AppContext) -> dict[str, Any]:
        api = c.auth.ensure_api()
        catalog = c.catalog_store.get(api)
        payload: dict[str, Any] = {"ok": True, "homes": catalog.homes}
        if catalog.warnings:
            payload["warnings"] = catalog.warnings
        return payload

    return _run(_do)


@mcp.tool(annotations={"readOnlyHint": True})
def list_devices(
    room: Optional[str] = None,
    home: Optional[str] = None,
    online_only: bool = False,
) -> dict[str, Any]:
    """列出米家设备（结果有缓存，默认 300 秒，可用 refresh_devices 强制刷新）。

    每个设备包含 did、name、room、home、category_name、model、online、spec_type。
    控制时可直接把 name 传给控制工具；同名设备请同时传 room 或用 did。

    参数:
        room: 可选，按房间名过滤（支持部分匹配，例如 "客厅"）。
        home: 可选，按家庭名过滤。
        online_only: 仅返回在线设备。
    """
    def _do(c: AppContext) -> dict[str, Any]:
        api = c.auth.ensure_api()
        catalog = c.catalog_store.get(api)
        devices = catalog.filter(room=room, home=home, online_only=online_only)
        payload: dict[str, Any] = {
            "ok": True,
            "count": len(devices),
            "devices": [device.summary() for device in devices],
        }
        if catalog.warnings:
            payload["warnings"] = catalog.warnings
        return payload

    return _run(_do)


@mcp.tool(annotations={"readOnlyHint": True})
def refresh_devices() -> dict[str, Any]:
    """强制刷新家庭/设备/场景缓存（例如在米家 App 里改了设备名或新加了设备后调用）。"""
    def _do(c: AppContext) -> dict[str, Any]:
        api = c.auth.ensure_api()
        catalog = c.catalog_store.get(api, force=True)
        payload: dict[str, Any] = {
            "ok": True,
            "devices": len(catalog.devices),
            "homes": len(catalog.homes),
            "scenes": len(catalog.scenes),
        }
        if catalog.warnings:
            payload["warnings"] = catalog.warnings
        return payload

    return _run(_do)


@mcp.tool(annotations={"readOnlyHint": True})
def list_scenes(home: Optional[str] = None) -> dict[str, Any]:
    """列出米家 App 中定义的手动场景（scene_id、名称、所属家庭）。

    参数:
        home: 可选，按家庭名过滤。
    """
    def _do(c: AppContext) -> dict[str, Any]:
        api = c.auth.ensure_api()
        catalog = c.catalog_store.get(api)
        scenes = list(catalog.scenes)
        if home:
            wanted = home.strip().lower()
            scenes = [
                scene
                for scene in scenes
                if wanted in str(scene.get("home_name", "")).lower()
                or str(scene.get("home_name", "")).lower() in wanted
            ]
        payload: dict[str, Any] = {"ok": True, "count": len(scenes), "scenes": scenes}
        if catalog.warnings:
            payload["warnings"] = catalog.warnings
        return payload

    return _run(_do)


@mcp.tool(annotations={"readOnlyHint": True})
def get_device_status(device: str, room: Optional[str] = None) -> dict[str, Any]:
    """读取单个设备当前状态（批量读出全部可读属性）。

    参数:
        device: 设备名称（支持 "卧室台灯" 这类房间+名称，支持模糊匹配）或 did；
            匹配到多个设备时会返回候选列表。
        room: 可选，房间名，用于消除同名设备歧义。

    返回 properties（属性名 -> 值；枚举值为 {"value": 数字, "text": "中文含义"}）、
    writable_properties（可写属性名）和 actions（可用动作名）。
    """
    def _do(c: AppContext) -> dict[str, Any]:
        api = c.auth.ensure_api()
        catalog = c.catalog_store.get(api)
        dev = catalog.resolve(device, room=room)
        return {"ok": True, **get_device_status_impl(api, c.specs, dev)}

    return _run(_do)


@mcp.tool(annotations={"readOnlyHint": True})
def get_device_capabilities(device: str, room: Optional[str] = None) -> dict[str, Any]:
    """查看设备支持的全部属性、读写权限、取值范围/枚举值和可用动作（来自 MIoT 规格）。

    写操作前如果不确定属性名、枚举含义或数值范围，先调用本工具。

    参数:
        device: 设备名称（可带房间前缀）或 did；模糊匹配失败时会返回候选。
        room: 可选，房间名，用于消除同名歧义。
    """
    def _do(c: AppContext) -> dict[str, Any]:
        api = c.auth.ensure_api()
        catalog = c.catalog_store.get(api)
        dev = catalog.resolve(device, room=room)
        return {"ok": True, **get_device_capabilities_impl(c.specs, dev)}

    return _run(_do)


@mcp.tool(annotations={"readOnlyHint": True})
def get_home_snapshot(
    room: Optional[str] = None,
    home: Optional[str] = None,
    full: bool = False,
) -> dict[str, Any]:
    """一次调用拉取全屋设备状态（按家庭 -> 房间分组），适合回答“家里现在什么情况”。

    默认只读取在线设备的常用状态属性（开关、亮度、色温、温湿度、模式、位置等）；
    同一设备的属性会合并成一次批量请求。离线设备 state 为空对象。
    返回 homes（分组设备列表）、attention（规格获取或读取失败的设备）、device_count。

    参数:
        room: 可选，只查看某个房间（部分匹配）。
        home: 可选，只查看某个家庭。
        full: true 时读取设备全部可读属性（更慢、返回更大，默认 false）。
    """
    def _do(c: AppContext) -> dict[str, Any]:
        api = c.auth.ensure_api()
        catalog = c.catalog_store.get(api)
        snapshot = build_snapshot(api, c.specs, catalog, room=room, home=home, full=full)
        payload: dict[str, Any] = {"ok": True, **snapshot}
        if catalog.warnings:
            payload["warnings"] = catalog.warnings
        if not snapshot["homes"]:
            payload["note"] = "没有匹配到设备；可去掉 room/home 过滤或调用 list_devices 查看全部设备"
        return payload

    return _run(_do)


# ============================================================= control tools
@mcp.tool(annotations={"readOnlyHint": False})
def control_device(
    device: str,
    power: Optional[bool] = None,
    brightness: Optional[int] = None,
    color_temperature: Optional[int] = None,
    target_temperature: Optional[float] = None,
    mode: Optional[Union[str, int]] = None,
    fan_level: Optional[int] = None,
    cover_position: Optional[int] = None,
    room: Optional[str] = None,
) -> dict[str, Any]:
    """控制设备的一组常用属性（一次请求批量下发；需要配置 [control] enabled = true）。

    只传需要修改的字段，例如“把卧室台灯亮度调到 30%”：
    control_device(device="卧室台灯", brightness=30)。设备不支持某个字段时会报错并列出可写属性；
    不确定能力时先调用 get_device_capabilities。

    参数:
        device: 设备名称（可带房间前缀，如 "卧室台灯"）或 did。
        room: 可选，房间名，用于消除同名设备歧义。
        power: 开关，true=开 / false=关。
        brightness: 亮度百分比（按设备范围，通常 1-100）。
        color_temperature: 色温开尔文值（按设备范围，通常 2700-6500）。
        target_temperature: 目标温度（℃）。
        mode: 模式，可传枚举数字或枚举文本（如 2 或 "制冷"）。
        fan_level: 风速档位（枚举值，可用 get_device_capabilities 查询）。
        cover_position: 窗帘/开合设备目标位置百分比（通常 0=关，100=开）。
    """
    updates = {
        "power": power,
        "brightness": brightness,
        "color_temperature": color_temperature,
        "target_temperature": target_temperature,
        "mode": mode,
        "fan_level": fan_level,
        "cover_position": cover_position,
    }

    def _do(c: AppContext) -> dict[str, Any]:
        api = c.auth.ensure_api()
        catalog = c.catalog_store.get(api)
        dev = catalog.resolve(device, room=room)
        return control_device_impl(api, c.specs, c.safety, dev, updates)

    return _run(_do)


@mcp.tool(annotations={"readOnlyHint": False})
def set_property(
    device: str,
    property_name: str,
    value: Union[str, int, float, bool],
    room: Optional[str] = None,
) -> dict[str, Any]:
    """设置设备的任意可写 MIoT 属性（高级接口；属性名可从 get_device_capabilities 获取）。

    value 支持布尔/数字/文本；枚举值可传数字或枚举文本（如 "制冷"）。
    服务端会按 MIoT 规格校验类型、范围、步长和枚举值。

    参数:
        device: 设备名称（可带房间前缀）或 did。
        property_name: 属性名，如 "brightness"、"color-temperature"、"on"。
        value: 目标值。
        room: 可选，房间名，用于消除同名设备歧义。
    """
    def _do(c: AppContext) -> dict[str, Any]:
        api = c.auth.ensure_api()
        catalog = c.catalog_store.get(api)
        dev = catalog.resolve(device, room=room)
        return set_property_impl(api, c.specs, c.safety, dev, property_name, value)

    return _run(_do)


@mcp.tool(annotations={"readOnlyHint": False})
def run_action(
    device: str,
    action_name: str,
    value: Optional[list[Union[str, int, float, bool]]] = None,
    room: Optional[str] = None,
) -> dict[str, Any]:
    """执行设备动作（动作名可从 get_device_capabilities 获取，例如 toggle）。

    参数:
        device: 设备名称（可带房间前缀）或 did。
        action_name: 动作名，如 "toggle"。
        value: 可选，动作参数列表（按动作定义传递）。
        room: 可选，房间名，用于消除同名设备歧义。

    注意：能通过小爱语音触达全屋设备的动作（execute-text-directive）已被禁用。
    """
    def _do(c: AppContext) -> dict[str, Any]:
        api = c.auth.ensure_api()
        catalog = c.catalog_store.get(api)
        dev = catalog.resolve(device, room=room)
        return run_action_impl(api, c.specs, c.safety, dev, action_name, value)

    return _run(_do)


@mcp.tool(annotations={"readOnlyHint": False})
def run_scene(scene: str, home: Optional[str] = None) -> dict[str, Any]:
    """执行米家 App 中定义的手动场景（需要 [control] enabled = true 且 allow_scenes = true）。

    参数:
        scene: 场景名称或 scene_id；名称需唯一，同名时请先用 list_scenes 获取 scene_id。
        home: 可选，按家庭名过滤。

    注意：场景内容是用户在米家 App 定义的，不受设备 allow/deny 白名单约束。
    """
    def _do(c: AppContext) -> dict[str, Any]:
        api = c.auth.ensure_api()
        catalog = c.catalog_store.get(api)
        return run_scene_impl(api, catalog, c.safety, scene, home=home)

    return _run(_do)


def main() -> None:
    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    logger.setLevel(logging.INFO)
    try:
        c = ctx()
    except Exception as exc:
        logger.error("启动失败（配置或状态目录不可用）: %s", exc)
        raise SystemExit(1) from exc
    logger.info(
        "mijia-mcp 启动：配置目录=%s，控制开关=%s，认证文件=%s",
        c.cfg.state_dir,
        "开启" if c.cfg.control.enabled else "关闭（只读）",
        c.cfg.auth_path,
    )
    mcp.run(show_banner=False)


if __name__ == "__main__":
    main()
