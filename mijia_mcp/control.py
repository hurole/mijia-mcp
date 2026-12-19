"""MIoT spec handling, batched property access, device control and scenes."""

from __future__ import annotations

import json
import re
import threading
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from mijiaAPI import get_device_info

from .devices import Catalog, Device
from .errors import MijiaMCPError
from .safety import Safety

CORE_PROP_NAMES = {
    "on",
    "brightness",
    "color_temperature",
    "color_temp",
    "mode",
    "target_temperature",
    "current_temperature",
    "temperature",
    "relative_humidity",
    "humidity",
    "fan_level",
    "speed_level",
    "target_position",
    "current_position",
    "battery_level",
}

FIELD_PROP_CANDIDATES: dict[str, tuple[str, ...]] = {
    "power": ("on",),
    "brightness": ("brightness",),
    "color_temperature": ("color-temperature",),
    "target_temperature": ("target-temperature",),
    "mode": ("mode",),
    "fan_level": ("fan-level", "fan-speed-level", "speed-level"),
    "cover_position": ("target-position",),
}


def _prop_key(name: str) -> str:
    return str(name or "").strip().lower().replace("-", "_").replace(" ", "_")


def _action_key(name: str) -> str:
    return str(name or "").strip().lower().replace("_", "-")


def _format_options(value_list: list[dict]) -> str:
    parts = []
    for item in value_list or []:
        text = item.get("desc_zh_cn") or item.get("description") or ""
        parts.append(f"{item.get('value')}={text}" if text else str(item.get("value")))
    return "、".join(parts)


def display_value(prop: dict, value: Any) -> Any:
    """Turn enum values into {"value": 2, "text": "制冷"}; keep scalars as-is."""
    for item in prop.get("value-list") or []:
        if item.get("value") == value:
            text = item.get("desc_zh_cn") or item.get("description") or ""
            if text:
                return {"value": value, "text": text}
            break
    return value


def _coerce_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(int(value))
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1", "on", "yes", "开", "开启", "打开"):
            return True
        if text in ("false", "0", "off", "no", "关", "关闭", "关上"):
            return False
    raise MijiaMCPError(f"无效的布尔值: {value!r}（可用 true/false）")


def coerce_value(prop: dict, value: Any) -> Any:
    name = prop.get("name", "?")
    vtype = prop.get("type", "")
    value_list = prop.get("value-list") or []
    if isinstance(value, str):
        value = value.strip()

    if vtype == "bool":
        return _coerce_bool(value)

    if value_list:
        if isinstance(value, str):
            if re.fullmatch(r"-?\d+", value):
                value = int(value)
            else:
                lowered = value.lower()
                exact = [
                    item
                    for item in value_list
                    if lowered
                    and lowered
                    in {
                        str(item.get("desc_zh_cn", "")).strip().lower(),
                        str(item.get("description", "")).strip().lower(),
                    }
                ]
                partial = [
                    item
                    for item in value_list
                    if lowered
                    and lowered
                    in (
                        str(item.get("desc_zh_cn", ""))
                        + "/"
                        + str(item.get("description", ""))
                    ).lower()
                ]
                chosen = exact or partial
                if len(chosen) == 1:
                    value = chosen[0].get("value")
                elif len(chosen) > 1:
                    raise MijiaMCPError(
                        f"属性 {name} 的值 {value!r} 匹配多个枚举项: {_format_options(chosen)}"
                    )
                else:
                    raise MijiaMCPError(
                        f"属性 {name} 的值 {value!r} 无效；可选: {_format_options(value_list)}"
                    )
        elif isinstance(value, float) and value.is_integer():
            value = int(value)
        allowed = [item.get("value") for item in value_list]
        if value not in allowed:
            raise MijiaMCPError(
                f"属性 {name} 的值 {value!r} 无效；可选: {_format_options(value_list)}"
            )
        return value

    if vtype in ("int", "uint"):
        if isinstance(value, bool):
            value = int(value)
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise MijiaMCPError(f"属性 {name} 需要整数，收到 {value!r}")
    elif vtype == "float":
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise MijiaMCPError(f"属性 {name} 需要数字，收到 {value!r}")
    elif vtype == "string":
        if not isinstance(value, str):
            value = str(value)
    else:
        raise MijiaMCPError(f"属性 {name} 的类型 {vtype!r} 暂不支持")

    if vtype in ("int", "uint", "float"):
        rng = prop.get("range")
        if rng and len(rng) >= 2:
            low, high = rng[0], rng[1]
            if value < low or value > high:
                raise MijiaMCPError(f"属性 {name} 的值 {value!r} 超出范围 {low}~{high}")
            step = rng[2] if len(rng) >= 3 else None
            if step not in (None, 0, 1):
                ratio = (value - low) / step
                if abs(ratio - round(ratio)) > 1e-6:
                    raise MijiaMCPError(
                        f"属性 {name} 的值 {value!r} 需满足步长 {step}（从 {low} 起）"
                    )
    return value


class Spec:
    def __init__(self, info: dict) -> None:
        self.info = info
        self.props: list[dict] = list(info.get("properties") or [])
        self.actions: list[dict] = list(info.get("actions") or [])
        self._props: dict[str, dict] = {}
        for prop in self.props:
            self._props.setdefault(_prop_key(prop.get("name", "")), prop)

    def find_prop(self, *names: str) -> Optional[dict]:
        for name in names:
            prop = self._props.get(_prop_key(name))
            if prop is not None:
                return prop
        return None

    def find_action(self, name: str) -> Optional[dict]:
        wanted = _action_key(name)
        for action in self.actions:
            if _action_key(action.get("name", "")) == wanted:
                return action
        return None

    def readable_props(self) -> list[dict]:
        return [prop for prop in self.props if "r" in (prop.get("rw") or "")]

    def writable_names(self) -> list[str]:
        return [prop["name"] for prop in self.props if "w" in (prop.get("rw") or "")]

    def action_names(self) -> list[str]:
        return [action["name"] for action in self.actions]


class SpecRepository:
    """Device specs from miot-spec.org, cached on disk (under state_dir/specs)
    and in memory."""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._specs: dict[str, Spec] = {}

    def get(self, device: Device) -> Spec:
        spec_type = str(device.spec_type or "").strip()
        if not spec_type:
            raise MijiaMCPError(
                f"设备 {device.name!r} 缺少 spec_type（可能是旧版 miIO 设备），暂不支持 MIoT 控制"
            )
        with self._lock:
            if spec_type in self._specs:
                return self._specs[spec_type]
            try:
                info = get_device_info(spec_type, cache_path=self.cache_dir)
            except Exception as exc:
                raise MijiaMCPError(
                    f"获取设备 {device.name!r} 的 MIoT 规格失败（spec_type={spec_type}）: {exc}"
                )
            spec = Spec(info)
            self._specs[spec_type] = spec
            return spec


def select_readable_props(spec: Spec, full: bool = False) -> list[dict]:
    readable = spec.readable_props()
    if full:
        return readable
    core = [prop for prop in readable if _prop_key(prop.get("name", "")) in CORE_PROP_NAMES]
    return core or readable[:5]


def _collect_results(ret: Any, out: dict) -> None:
    if isinstance(ret, dict):
        ret = [ret]
    for item in ret or []:
        if not isinstance(item, dict):
            continue
        key = (str(item.get("did", "")), item.get("siid"), item.get("piid"))
        out[key] = item


def query_props(
    api, items: list[tuple[Device, dict]], chunk_size: int = 50
) -> tuple[dict, dict]:
    """Batch-read properties. Returns (results_by_key, failures_by_did).

    Falls back to per-device batches when a chunk request fails.
    """
    results: dict = {}
    failures: dict = {}
    for start in range(0, len(items), chunk_size):
        chunk = items[start : start + chunk_size]
        params = []
        for device, prop in chunk:
            method = prop.get("method") or {}
            params.append(
                {
                    "did": device.did,
                    "siid": method.get("siid"),
                    "piid": method.get("piid"),
                }
            )
        try:
            _collect_results(api.get_devices_prop(params), results)
            continue
        except Exception:
            pass
        grouped: dict[str, tuple[Device, list[dict]]] = {}
        for device, prop in chunk:
            method = prop.get("method") or {}
            entry = grouped.setdefault(device.did, (device, []))
            entry[1].append(
                {
                    "did": device.did,
                    "siid": method.get("siid"),
                    "piid": method.get("piid"),
                }
            )
        for did, (_, device_params) in grouped.items():
            try:
                _collect_results(api.get_devices_prop(device_params), results)
            except Exception as exc:
                failures[did] = str(exc)
    return results, failures


def _result_for(results: dict, device: Device, prop: dict) -> Optional[dict]:
    method = prop.get("method") or {}
    return results.get((device.did, method.get("siid"), method.get("piid")))


def _state_from_results(
    device: Device, props: list[dict], results: dict, failures: dict
) -> dict:
    state: dict = {}
    did_failed = device.did in failures
    for prop in props:
        name = prop.get("name", "?")
        result = _result_for(results, device, prop)
        if result is None:
            if did_failed:
                state[name] = f"<读取失败: {failures[device.did]}>"
            continue
        code = result.get("code", 0)
        if code != 0:
            state[name] = f"<读取失败 code={code}>"
        else:
            state[name] = display_value(prop, result.get("value"))
    return state


def get_device_capabilities_impl(specs: SpecRepository, device: Device) -> dict:
    spec = specs.get(device)
    properties = []
    for prop in spec.props:
        entry: dict[str, Any] = {
            "name": prop.get("name", ""),
            "description": prop.get("description", ""),
            "type": prop.get("type", ""),
            "rw": prop.get("rw", ""),
        }
        if prop.get("range"):
            entry["range"] = prop["range"]
        if prop.get("value-list"):
            entry["values"] = [
                {
                    "value": item.get("value"),
                    "text": item.get("desc_zh_cn") or item.get("description") or "",
                }
                for item in prop["value-list"]
            ]
        properties.append(entry)
    actions = [
        {"name": action.get("name", ""), "description": action.get("description", "")}
        for action in spec.actions
    ]
    return {
        "device": device.summary(),
        "spec_name": spec.info.get("name", ""),
        "properties": properties,
        "actions": actions,
    }


def get_device_status_impl(api, specs: SpecRepository, device: Device) -> dict:
    spec = specs.get(device)
    props = select_readable_props(spec, full=True)
    results, failures = query_props(api, [(device, prop) for prop in props])
    state = _state_from_results(device, props, results, failures)
    payload: dict[str, Any] = {
        "device": device.summary(),
        "spec_name": spec.info.get("name", ""),
        "properties": state,
        "writable_properties": spec.writable_names(),
        "actions": spec.action_names(),
    }
    if device.did in failures:
        payload["read_error"] = failures[device.did]
    return payload


def build_snapshot(
    api,
    specs: SpecRepository,
    catalog: Catalog,
    room: Optional[str] = None,
    home: Optional[str] = None,
    full: bool = False,
) -> dict:
    devices = catalog.filter(room=room, home=home)
    attention: list[dict] = []
    prepared: list[tuple[Device, list[dict]]] = []
    items: list[tuple[Device, dict]] = []

    for device in devices:
        try:
            spec = specs.get(device)
        except MijiaMCPError as exc:
            attention.append(
                {
                    "device": device.name,
                    "did": device.did,
                    "room": device.room,
                    "issue": str(exc),
                }
            )
            continue
        props = select_readable_props(spec, full=full)
        prepared.append((device, props))
        if device.online:
            items.extend((device, prop) for prop in props)

    results, failures = query_props(api, items) if items else ({}, {})

    homes_grouped: dict[str, dict] = {}
    for device, props in prepared:
        state = (
            _state_from_results(device, props, results, failures)
            if device.online
            else {}
        )
        if device.did in failures and device.online:
            attention.append(
                {
                    "device": device.name,
                    "did": device.did,
                    "room": device.room,
                    "issue": failures[device.did],
                }
            )
        home_group = homes_grouped.setdefault(
            device.home_name or "未知家庭", {"rooms": {}}
        )
        room_group = home_group["rooms"].setdefault(device.room or "未分配", [])
        room_group.append(
            {
                "name": device.name,
                "did": device.did,
                "category_name": device.category_name,
                "model": device.model,
                "online": device.online,
                "state": state,
            }
        )

    return {
        "homes": homes_grouped,
        "attention": attention,
        "device_count": len(prepared),
        "fetched_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "catalog_fetched_at": datetime.fromtimestamp(catalog.fetched_at)
        .astimezone()
        .isoformat(timespec="seconds"),
    }


def _applied_entry(prop: dict, value: Any) -> dict:
    entry: dict[str, Any] = {"property": prop.get("name", ""), "value": value}
    shown = display_value(prop, value)
    if isinstance(shown, dict):
        entry["text"] = shown.get("text", "")
    return entry


def _write_results(ret: Any, expected_count: int) -> list[dict]:
    results = ret if isinstance(ret, list) else [ret]
    if not results or len(results) != expected_count:
        raise MijiaMCPError(f"设备回执条数不符：预期 {expected_count} 条，收到 {len(results)} 条")
    for item in results:
        code = item.get("code") if isinstance(item, dict) else None
        if type(code) is not int:
            raise MijiaMCPError("设备回执缺少有效的整数 code")
        if code not in (0, 1):
            raise MijiaMCPError(f"设备返回错误: {json.dumps(item, ensure_ascii=False)}")
    return results


def _property_key(item: dict) -> tuple[str, int, int]:
    did, siid, piid = (item.get(key) for key in ("did", "siid", "piid"))
    if not isinstance(did, str) or not did or type(siid) is not int or type(piid) is not int:
        raise MijiaMCPError("设备属性回执缺少有效的 did、siid 或 piid")
    return did, siid, piid


def _send_props(
    api,
    safety: Safety,
    device: Device,
    action: str,
    params: list[dict],
    detail_obj: dict,
    applied: dict,
) -> dict:
    detail = json.dumps(detail_obj, ensure_ascii=False)
    expected = Counter(_property_key(param) for param in params)
    try:
        payload = params[0] if len(params) == 1 else params
        ret = api.set_devices_prop(payload)
    except Exception as exc:
        safety.audit(action, device.summary(), detail, result=f"error: {exc}")
        raise MijiaMCPError(f"设置设备属性失败: {exc}") from exc

    try:
        results = _write_results(ret, len(params))
        if Counter(_property_key(item) for item in results) != expected:
            raise MijiaMCPError("设备属性回执与请求不匹配（目标错误、缺项或重复）")
    except MijiaMCPError as exc:
        safety.audit(action, device.summary(), detail, result=f"failed: {exc}")
        raise MijiaMCPError(f"{exc}；部分属性可能已变更，请先回读设备状态，不要直接重试") from exc

    unconfirmed = any(item["code"] == 1 for item in results)
    safety.audit(
        action,
        device.summary(),
        detail,
        result="accepted_unconfirmed" if unconfirmed else "ok",
    )
    payload_out: dict[str, Any] = {
        "ok": True,
        "device": device.summary(),
        "applied": applied,
        "results": results,
    }
    if unconfirmed:
        payload_out["note"] = "部分指令返回 code=1：网关已接收但无法确认执行结果，请回读设备状态"
    return payload_out


def control_device_impl(
    api,
    specs: SpecRepository,
    safety: Safety,
    device: Device,
    updates: dict[str, Any],
) -> dict:
    updates = {key: value for key, value in updates.items() if value is not None}
    if not updates:
        raise MijiaMCPError(
            "未提供任何控制参数（可用: power, brightness, color_temperature, "
            "target_temperature, mode, fan_level, cover_position）"
        )
    # Safety gate first so blocked devices never expose capability errors.
    safety.authorize(
        "control_device",
        device.summary(),
        json.dumps({"requested": updates}, ensure_ascii=False, default=str),
    )
    spec = specs.get(device)
    params: list[dict] = []
    applied: dict[str, dict] = {}
    for field, value in updates.items():
        candidates = FIELD_PROP_CANDIDATES[field]
        prop = spec.find_prop(*candidates)
        if prop is None:
            raise MijiaMCPError(
                f"设备 {device.name!r} 不支持 {field}（未找到属性 {candidates[0]!r}）；"
                f"可写属性: {spec.writable_names() or '无'}"
            )
        if "w" not in (prop.get("rw") or ""):
            raise MijiaMCPError(
                f"设备 {device.name!r} 的属性 {prop['name']} 只读；可写属性: {spec.writable_names() or '无'}"
            )
        coerced = coerce_value(prop, value)
        params.append(
            {
                "did": device.did,
                "siid": prop["method"]["siid"],
                "piid": prop["method"]["piid"],
                "value": coerced,
            }
        )
        applied[field] = _applied_entry(prop, coerced)
    return _send_props(
        api, safety, device, "control_device", params, {"updates": applied}, applied
    )


def set_property_impl(
    api,
    specs: SpecRepository,
    safety: Safety,
    device: Device,
    prop_name: str,
    value: Any,
) -> dict:
    safety.authorize(
        "set_property",
        device.summary(),
        json.dumps({"property": prop_name, "value": value}, ensure_ascii=False, default=str),
    )
    spec = specs.get(device)
    prop = spec.find_prop(prop_name)
    if prop is None:
        raise MijiaMCPError(
            f"设备 {device.name!r} 没有属性 {prop_name!r}；可写属性: {spec.writable_names() or '无'}"
        )
    if "w" not in (prop.get("rw") or ""):
        raise MijiaMCPError(
            f"设备 {device.name!r} 的属性 {prop['name']} 只读；可写属性: {spec.writable_names() or '无'}"
        )
    coerced = coerce_value(prop, value)
    entry = _applied_entry(prop, coerced)
    params = [
        {
            "did": device.did,
            "siid": prop["method"]["siid"],
            "piid": prop["method"]["piid"],
            "value": coerced,
        }
    ]
    return _send_props(
        api,
        safety,
        device,
        "set_property",
        params,
        {"property": prop["name"], "value": coerced},
        {prop["name"]: entry},
    )


def run_action_impl(
    api,
    specs: SpecRepository,
    safety: Safety,
    device: Device,
    action_name: str,
    value: Any = None,
) -> dict:
    safety.authorize(
        "run_action",
        device.summary(),
        json.dumps({"action": action_name, "value": value}, ensure_ascii=False, default=str),
        action_name=action_name,
    )
    spec = specs.get(device)
    action = spec.find_action(action_name)
    if action is None:
        raise MijiaMCPError(
            f"设备 {device.name!r} 没有动作 {action_name!r}；可用动作: {spec.action_names() or '无'}"
        )
    method = action.get("method") or {}
    param: dict[str, Any] = {
        "did": device.did,
        "siid": method.get("siid"),
        "aiid": method.get("aiid"),
    }
    if value is not None:
        if not isinstance(value, (list, tuple)):
            value = [value]
        value = list(value)
        param["value"] = value

    detail = json.dumps({"action": action["name"], "value": value}, ensure_ascii=False)
    try:
        ret = api.run_action(param)
    except Exception as exc:
        safety.audit("run_action", device.summary(), detail, result=f"error: {exc}")
        raise MijiaMCPError(f"执行设备动作失败: {exc}") from exc

    try:
        results = _write_results(ret, 1)
    except MijiaMCPError as exc:
        safety.audit("run_action", device.summary(), detail, result=f"failed: {exc}")
        raise MijiaMCPError(f"{exc}；动作可能已执行，请勿直接重试") from exc

    unconfirmed = results[0]["code"] == 1
    safety.audit(
        "run_action",
        device.summary(),
        detail,
        result="accepted_unconfirmed" if unconfirmed else "ok",
    )
    payload: dict[str, Any] = {
        "ok": True,
        "device": device.summary(),
        "action": action["name"],
        "value": value,
        "results": results,
    }
    if unconfirmed:
        payload["note"] = "动作返回 code=1：网关已接收但无法确认执行结果"
    return payload


def run_scene_impl(api, catalog: Catalog, safety: Safety, scene_query: str, home: Optional[str] = None) -> dict:
    scene = catalog.resolve_scene(scene_query, home=home)
    detail = f"scene_id={scene.get('scene_id')}"
    safety.authorize_scene(scene, detail)
    pseudo_device = {
        "name": scene.get("name", ""),
        "did": scene.get("scene_id", ""),
        "home_name": scene.get("home_name", ""),
        "category": "scene",
    }
    try:
        ret = api.run_scene(scene["scene_id"], scene["home_id"])
    except Exception as exc:
        safety.audit("run_scene", pseudo_device, detail, result=f"error: {exc}")
        raise MijiaMCPError(f"执行场景失败: {exc}") from exc
    ok = bool(ret)
    safety.audit(
        "run_scene", pseudo_device, detail, result="ok" if ok else f"returned {ret!r}"
    )
    return {
        "ok": ok,
        "scene": scene,
        "result": ret,
        "message": f"场景 {scene.get('name')} 运行{'成功' if ok else '失败'}",
    }
