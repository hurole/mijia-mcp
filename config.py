"""Configuration loading for mijia-mcp.

The config file lives at ``$MIJIA_MCP_CONFIG`` (default
``~/.config/mijia-mcp/config.toml``) and is created with safe defaults on
first run.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_STATE_DIR = Path.home() / ".config" / "mijia-mcp"
DEFAULT_AUTH_PATH = Path.home() / ".config" / "mijia-api" / "auth.json"

DEFAULT_DENY = ["*摄像头*", "*门锁*", "*燃气*", "*水阀*"]

DEFAULT_CONFIG_TEMPLATE = """\
# mijia-mcp 配置文件（首次运行自动生成；修改后需重启 MCP 服务）

[server]
# 锁定的默认家庭名称；留空 "" 表示不限制（所有家庭）
default_home = ""
# 家庭/设备/场景列表的内存缓存秒数
cache_ttl = 300
# 认证文件路径；默认与 mijiaAPI 共用，通常无需修改
# auth_path = "~/.config/mijia-api/auth.json"

[control]
# 是否允许写操作（控制设备/执行场景）。false = 只读
enabled = false
# 允许控制的设备白名单；空列表 = 除黑名单/危险设备外全部允许
# 支持通配符，如 "客厅*"；匹配 设备名、房间、did、model
allow = []
# 黑名单，始终优先于白名单
deny = ["*摄像头*", "*门锁*", "*燃气*", "*水阀*"]
# 危险设备（锁/摄像头/燃气阀/水阀/保险箱）：false 时必须在 allow 里用精确设备名或 did 放行
allow_dangerous = false
# 是否允许执行米家手动场景（场景内容在米家 App 定义，不受 allow/deny 约束）
allow_scenes = true
"""


@dataclass
class ControlConfig:
    enabled: bool = False
    allow: list[str] = field(default_factory=list)
    deny: list[str] = field(default_factory=lambda: list(DEFAULT_DENY))
    allow_dangerous: bool = False
    allow_scenes: bool = True


@dataclass
class Config:
    state_dir: Path
    auth_path: Path
    default_home: str = ""
    cache_ttl: int = 300
    audit_log: Path | None = None
    control: ControlConfig = field(default_factory=ControlConfig)

    def __post_init__(self) -> None:
        if self.audit_log is None:
            self.audit_log = self.state_dir / "audit.log"


def _default_state_dir() -> Path:
    return Path(os.environ.get("MIJIA_MCP_STATE_DIR", str(DEFAULT_STATE_DIR))).expanduser()


def _control_bool(values: dict, key: str, default: bool) -> bool:
    value = values.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"control.{key} 必须是 TOML 布尔值（true 或 false，不加引号）")
    return value


def _control_patterns(values: dict, key: str, default: list[str]) -> list[str]:
    value = values.get(key, default)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"control.{key} 必须是字符串数组")
    return list(value)


def load_config() -> Config:
    state_dir = _default_state_dir()
    state_dir.mkdir(parents=True, exist_ok=True)

    config_path = Path(
        os.environ.get("MIJIA_MCP_CONFIG", str(state_dir / "config.toml"))
    ).expanduser()
    if not config_path.exists():
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(DEFAULT_CONFIG_TEMPLATE, encoding="utf-8")

    with config_path.open("rb") as fh:
        data = tomllib.load(fh)

    server = data.get("server", {}) or {}
    control_raw = data.get("control", {})
    if not isinstance(control_raw, dict):
        raise ValueError("[control] 必须是 TOML 配置表")

    control = ControlConfig(
        enabled=_control_bool(control_raw, "enabled", False),
        allow=_control_patterns(control_raw, "allow", []),
        deny=_control_patterns(control_raw, "deny", DEFAULT_DENY),
        allow_dangerous=_control_bool(control_raw, "allow_dangerous", False),
        allow_scenes=_control_bool(control_raw, "allow_scenes", True),
    )

    auth_env = os.environ.get("MIJIA_MCP_AUTH")
    auth_value = auth_env or server.get("auth_path") or str(DEFAULT_AUTH_PATH)
    auth_path = Path(str(auth_value)).expanduser()

    return Config(
        state_dir=state_dir,
        auth_path=auth_path,
        default_home=str(server.get("default_home", "") or ""),
        cache_ttl=int(server.get("cache_ttl", 300) or 300),
        control=control,
    )
