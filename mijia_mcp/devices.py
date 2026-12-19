"""Device catalog: cached homes / rooms / devices / scenes plus human-friendly
name resolution ("卧室台灯" -> device).
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from .config import Config
from .errors import MijiaMCPError

CATEGORY_NAMES = {
    "light": "灯",
    "ceiling-light": "吸顶灯",
    "ambient-light": "氛围灯",
    "air-conditioner": "空调",
    "outlet": "插座",
    "switch": "开关",
    "curtain": "窗帘",
    "sensor": "传感器",
    "temperature-humidity-sensor": "温湿度传感器",
    "motion-sensor": "人体传感器",
    "contact-sensor": "门窗传感器",
    "vacuum": "扫地机",
    "robot-vacuum": "扫地机",
    "speaker": "音箱",
    "fan": "风扇",
    "heater": "取暖器",
    "water-heater": "热水器",
    "humidifier": "加湿器",
    "air-purifier": "空气净化器",
    "cooker": "电饭煲",
    "electric-cooker": "电饭煲",
    "kettle": "电热水壶",
    "refrigerator": "冰箱",
    "washing-machine": "洗衣机",
    "dishwasher": "洗碗机",
    "dryer": "烘干机",
    "lock": "门锁",
    "camera": "摄像头",
    "gateway": "网关",
    "router": "路由器",
    "feeder": "喂食器",
    "pet-feeder": "喂食器",
    "bed": "床",
    "massage-chair": "按摩椅",
    "thermostat": "温控器",
    "window-opener": "开窗器",
    "pet-waterer": "饮水机",
}


@dataclass
class Device:
    did: str
    name: str
    model: str = ""
    spec_type: str = ""
    category: str = ""
    category_name: str = ""
    home_id: str = ""
    home_name: str = ""
    room: str = ""
    online: bool = True
    shared: bool = False

    def summary(self) -> dict:
        return {
            "did": self.did,
            "name": self.name,
            "model": self.model,
            "category": self.category,
            "category_name": self.category_name,
            "home": self.home_name,
            "room": self.room,
            "online": self.online,
            "shared": self.shared,
            "spec_type": self.spec_type,
        }


class DeviceLookupError(MijiaMCPError):
    """Raised when a device name cannot be resolved unambiguously."""


def _norm(value: str) -> str:
    return re.sub(r"[\s\-_/·:：]+", "", str(value or "").lower())


def _bigrams(value: str) -> set[str]:
    if len(value) < 2:
        return {value} if value else set()
    return {value[i : i + 2] for i in range(len(value) - 1)}


def _similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    ga, gb = _bigrams(a), _bigrams(b)
    return 2.0 * len(ga & gb) / (len(ga) + len(gb))


def _score(query: str, device: Device) -> int:
    q = _norm(query)
    if not q:
        return 0
    if q == _norm(device.did):
        return 1000

    name = _norm(device.name)
    room = _norm(device.room)
    variants = {variant for variant in (name, room + name, name + room) if variant}
    if q in variants:
        return 500

    best = 0
    for variant in variants:
        if q in variant or variant in q:
            shorter = min(len(q), len(variant))
            longer = max(len(q), len(variant))
            best = max(best, 300 + int(100 * shorter / longer))
        sim = _similarity(q, variant)
        if sim >= 0.5:
            best = max(best, int(sim * 240))
    return best


def _online_flag(raw: dict) -> bool:
    for key in ("isOnline", "online", "is_online"):
        if key in raw:
            value = raw[key]
            if isinstance(value, str):
                return value.strip().lower() not in ("0", "false", "off")
            return bool(value)
    return True


def _category_of(spec_type: str, model: str) -> tuple[str, str]:
    category = ""
    parts = str(spec_type or "").split(":")
    if len(parts) > 3:
        category = parts[3]
    name = CATEGORY_NAMES.get(category, "")
    if not category and model:
        token = str(model).split(".")[1] if "." in str(model) else ""
        category = token or ""
        name = CATEGORY_NAMES.get(category, "")
    return category, name or category


@dataclass
class Catalog:
    homes: list[dict]
    devices: list[Device]
    scenes: list[dict]
    fetched_at: float
    warnings: list[str] = field(default_factory=list)

    # --------------------------------------------------------------- filtering
    def filter(
        self,
        room: Optional[str] = None,
        home: Optional[str] = None,
        online_only: bool = False,
    ) -> list[Device]:
        devices = self.devices
        if home:
            hn = _norm(home)
            devices = [
                d
                for d in devices
                if hn and (hn in _norm(d.home_name) or _norm(d.home_name) in hn)
            ]
        if room:
            rn = _norm(room)
            devices = [
                d for d in devices if rn and (rn in _norm(d.room) or _norm(d.room) in rn)
            ]
        if online_only:
            devices = [d for d in devices if d.online]
        return devices

    # --------------------------------------------------------------- resolving
    def resolve(
        self,
        query: str,
        room: Optional[str] = None,
        home: Optional[str] = None,
    ) -> Device:
        query = str(query or "").strip()
        if not query:
            raise DeviceLookupError("设备名称不能为空")

        pool = self.filter(room=room, home=home)
        if not pool:
            hint = []
            if room:
                hint.append(f"room={room!r}")
            if home:
                hint.append(f"home={home!r}")
            filter_text = "、".join(hint) if hint else "当前条件"
            raise DeviceLookupError(
                f"按{filter_text}筛选后没有设备；请去掉 room/home 过滤或调用 list_devices 查看全部设备"
            )

        scored = sorted(
            ((_score(query, device), device) for device in pool),
            key=lambda item: (-item[0], item[1].name),
        )
        top = scored[0][0] if scored else 0
        if top < 120:
            raise DeviceLookupError(self._not_found_message(query, pool, room))

        top_devices = [device for score, device in scored if score == top]
        if len(top_devices) > 1:
            raise DeviceLookupError(self._ambiguous_message(query, top_devices))

        second = scored[1][0] if len(scored) > 1 else 0
        if top < 500 and (top - second) < 40:
            raise DeviceLookupError(
                self._ambiguous_message(query, [device for _, device in scored[:5]])
            )
        return scored[0][1]

    @staticmethod
    def _label(device: Device) -> str:
        location = "/".join(part for part in (device.home_name, device.room) if part)
        prefix = f"[{location}] " if location else ""
        return f"{prefix}{device.name} (did={device.did}, model={device.model})"

    def _not_found_message(self, query: str, pool: list[Device], room: Optional[str]) -> str:
        examples = pool[:8]
        lines = [f"未找到设备: {query!r}"]
        if room:
            lines.append(f"（已限定 room={room!r}）")
        if examples:
            lines.append("可用设备示例:")
            lines.extend(f"- {self._label(device)}" for device in examples)
        lines.append("可以调用 list_devices 查看完整列表，或用更完整的名称 / did 重试")
        return "\n".join(lines)

    def _ambiguous_message(self, query: str, devices: list[Device]) -> str:
        lines = [f"{query!r} 匹配到多个设备，请用更完整的名称、room 或 did 指定:"]
        lines.extend(f"- {self._label(device)}" for device in devices)
        return "\n".join(lines)

    # ------------------------------------------------------------------ scenes
    def resolve_scene(self, query: str, home: Optional[str] = None) -> dict:
        query = str(query or "").strip()
        if not query:
            raise DeviceLookupError("场景名称不能为空")
        scenes = self.scenes
        if home:
            hn = _norm(home)
            scenes = [
                scene
                for scene in scenes
                if hn
                and (
                    hn in _norm(scene.get("home_name", ""))
                    or _norm(scene.get("home_name", "")) in hn
                )
            ]
        if not scenes:
            raise DeviceLookupError("没有可用场景；请先在米家 App 创建手动场景")

        for scene in scenes:
            if query == str(scene.get("scene_id")):
                return scene

        q = _norm(query)
        exact = [scene for scene in scenes if _norm(scene.get("name", "")) == q]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            raise DeviceLookupError(self._ambiguous_scene_message(query, exact))

        partial = [scene for scene in scenes if q and q in _norm(scene.get("name", ""))]
        if len(partial) == 1:
            return partial[0]
        if len(partial) > 1:
            raise DeviceLookupError(self._ambiguous_scene_message(query, partial))

        lines = [f"未找到场景: {query!r}", "可用场景:"]
        lines.extend(
            f"- {scene.get('name')} (scene_id={scene.get('scene_id')}, 家庭={scene.get('home_name', '')})"
            for scene in scenes[:10]
        )
        raise DeviceLookupError("\n".join(lines))

    @staticmethod
    def _ambiguous_scene_message(query: str, scenes: list[dict]) -> str:
        lines = [f"{query!r} 匹配到多个场景，请使用 scene_id 指定:"]
        lines.extend(
            f"- {scene.get('name')} (scene_id={scene.get('scene_id')}, 家庭={scene.get('home_name', '')})"
            for scene in scenes
        )
        return "\n".join(lines)


def load_catalog(api, cfg: Config) -> Catalog:
    warnings: list[str] = []

    homes_raw = api.get_homes_list() or []
    home_names = {
        str(home.get("id")): str(home.get("name") or "未命名家庭") for home in homes_raw
    }

    did_locations: dict[str, tuple[str, str]] = {}
    for home in homes_raw:
        home_name = str(home.get("name") or "未命名家庭")
        for room in home.get("roomlist", []) or []:
            room_name = str(room.get("name") or "未分配")
            for did in room.get("dids", []) or []:
                did_locations[str(did)] = (home_name, room_name)

    devices_raw = api.get_devices_list() or []

    shared_raw: list[dict] = []
    try:
        shared_raw = api.get_shared_devices_list() or []
    except Exception as exc:  # shared endpoint is optional
        warnings.append(f"获取共享设备失败: {exc}")

    scenes_raw: list[dict] = []
    try:
        scenes_raw = api.get_scenes_list() or []
    except Exception as exc:  # scenes are optional for basic control
        warnings.append(f"获取场景列表失败: {exc}")

    devices: dict[str, Device] = {}

    def add_device(raw: dict, *, shared: bool) -> None:
        did = str(raw.get("did") or "").strip()
        if not did or did in devices:
            return
        home_id = str(raw.get("home_id") or "")
        if home_id == "shared":
            home_name, room_name = "共享设备", "共享"
        else:
            home_name, room_name = did_locations.get(
                did, (home_names.get(home_id, "未知家庭"), "未分配")
            )
        spec_type = str(raw.get("spec_type") or "")
        model = str(raw.get("model") or "")
        category, category_name = _category_of(spec_type, model)
        devices[did] = Device(
            did=did,
            name=str(raw.get("name") or raw.get("model") or did),
            model=model,
            spec_type=spec_type,
            category=category,
            category_name=category_name,
            home_id=home_id,
            home_name=home_name,
            room=room_name,
            online=_online_flag(raw),
            shared=shared or home_id == "shared",
        )

    for raw in devices_raw:
        add_device(raw, shared=False)
    for raw in shared_raw:
        add_device(raw, shared=True)

    device_list = list(devices.values())

    # Optional default-home lock.
    default_home = (cfg.default_home or "").strip()
    homes_out: list[dict] = []
    if default_home:
        dh = _norm(default_home)
        matching_homes = [
            home
            for home in homes_raw
            if dh and (dh in _norm(str(home.get("name", ""))) or _norm(str(home.get("name", ""))) in dh)
        ]
        if not matching_homes:
            available = "、".join(
                str(home.get("name") or "未命名家庭") for home in homes_raw
            ) or "（无）"
            raise MijiaMCPError(
                f"配置的 default_home={default_home!r} 在账号中不存在；可用家庭: {available}"
            )
        homes_raw = matching_homes
        device_list = [device for device in device_list if device.home_name in {
            str(home.get("name") or "未命名家庭") for home in homes_raw
        } or device.shared]

    for home in homes_raw:
        rooms = []
        for room in home.get("roomlist", []) or []:
            rooms.append(
                {
                    "name": str(room.get("name") or "未分配"),
                    "device_count": len(room.get("dids", []) or []),
                }
            )
        homes_out.append(
            {
                "id": str(home.get("id", "")),
                "name": str(home.get("name") or "未命名家庭"),
                "rooms": rooms,
                "device_count": sum(room["device_count"] for room in rooms),
            }
        )

    device_list.sort(
        key=lambda d: (d.home_name != "共享设备", d.home_name, d.room, d.name, d.did)
    )

    allowed_home_names = {home["name"] for home in homes_out} | {"共享设备"}
    scenes: list[dict] = []
    for raw in scenes_raw:
        scene_id = str(raw.get("scene_id") or raw.get("id") or "").strip()
        if not scene_id:
            continue
        home_id = str(raw.get("home_id") or "")
        home_name = home_names.get(home_id, "")
        if default_home and home_name not in allowed_home_names:
            continue
        scenes.append(
            {
                "scene_id": scene_id,
                "name": str(raw.get("name") or ""),
                "home_id": home_id,
                "home_name": home_name,
            }
        )

    return Catalog(
        homes=homes_out,
        devices=device_list,
        scenes=scenes,
        fetched_at=time.time(),
        warnings=warnings,
    )


class CatalogStore:
    """In-memory TTL cache around ``load_catalog``."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self._lock = threading.RLock()
        self._catalog: Optional[Catalog] = None
        self._fetched_at = 0.0

    def get(self, api, force: bool = False) -> Catalog:
        with self._lock:
            now = time.time()
            if (
                self._catalog is not None
                and not force
                and (now - self._fetched_at) < max(0, self.cfg.cache_ttl)
            ):
                return self._catalog
            catalog = load_catalog(api, self.cfg)
            self._catalog = catalog
            self._fetched_at = time.time()
            return catalog

    def invalidate(self) -> None:
        with self._lock:
            self._catalog = None
            self._fetched_at = 0.0
