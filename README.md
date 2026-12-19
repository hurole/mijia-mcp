# mijia-mcp

![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB)
![FastMCP](https://img.shields.io/badge/MCP-FastMCP-5B4B8A)
![GPL-3.0-or-later](https://img.shields.io/badge/license-GPL--3.0--or--later-blue)

让 Hermes Agent、Claude Code、Cursor 等 MCP 客户端按米家 App 里的**房间和设备名**查状态、控制设备。例如：「看看家里有哪些灯开着」「打开卧室灯泡，把亮度调到最高」。

服务基于 FastMCP 和 [`mijiaAPI`](https://github.com/Do1e/mijia-api)，通过 stdio 与客户端通信，设备读写走小米云端（不是局域网直连）。**首次启动默认只读。**

## 快速开始

### 1. 接入客户端

需要 [uv](https://docs.astral.sh/uv/getting-started/installation/)、米家 App 和支持 stdio 的 MCP 客户端。客户端会用 `uvx` 从 PyPI 安装并启动服务，无需克隆仓库，也无需手动创建虚拟环境：

```json
{
  "mcpServers": {
    "mijia": {
      "command": "uvx",
      "args": ["mijia-mcp"]
    }
  }
}
```

若客户端找不到 `uvx`，将 `command` 改为它的绝对路径。**Hermes Agent** 可在 macOS 或 Linux 上用以下命令配置并检查工具是否可用：

```bash
hermes config set mcp_servers.mijia.command "$(command -v uvx)"
hermes config set mcp_servers.mijia.args '["mijia-mcp"]'
hermes mcp test mijia
```

配置完成后，在当前会话执行 `/reload-mcp`，或新开会话。`hermes mcp test` 只验证工具发现，不要用它做扫码登录。

要试用尚未发布到 PyPI 的仓库版本，可把客户端的 `args` 改为 `["--from", "git+https://github.com/hurole/mijia-mcp.git", "mijia-mcp"]`。

### 2. 扫码登录并读取状态

1. 在已接入 MCP 的会话中调用 `auth_status`。已有可用凭证时可以直接使用。
2. 需要登录时调用 `login`；打开返回的本地二维码图片 `qr_image` 或网页 `qr_page`，用米家 App 扫码。二维码通常约 120 秒过期，扫码期间请保持 MCP 客户端连接。
3. 调用 `login_status` 确认返回 `success`，再调用 `get_home_snapshot` 读取全屋状态。若 `login` 返回 `refreshed`，代表凭证已刷新，无需扫码。

凭证默认保存在 `~/.config/mijia-api/auth.json`，与 `mijiaAPI` 共用；不要将凭证提交到仓库或发到聊天中。服务会尝试刷新凭证，刷新失败时再扫码登录。

## 开启设备控制

首次启动会生成 `~/.config/mijia-mcp/config.toml`。建议先只放行需要的设备，例如在现有 `[control]` 段修改以下字段（设备名请换成米家 App 里的名称）：

```toml
[control]
enabled = true
allow = ["灯泡"]
allow_scenes = false
```

其他字段保持原样。修改后需重启 MCP 服务进程；在 Hermes 中可执行 `/reload-mcp`。

**示例：开灯并调到最亮。** 先用 `get_device_capabilities` 读取该灯 `brightness` 的上限，再用 `control_device` 在一次调用中下发 `power=true` 和该亮度值。亮度并不总是 `0–100`；例如部分灯泡的范围是 `1–65535`。最后用 `get_device_status` 回读开关和亮度。

### 控制规则与回执

- `deny` 优先于 `allow`；`allow` 为空时，普通设备并非全部禁止，仍会执行黑名单和危险设备规则。规则可用通配符，匹配设备名、房间、型号、分类或 `did` 等。
- 门锁、摄像头、燃气阀、水阀等设备有额外限制。`allow_dangerous = false` 时，只有 `allow` 里的确切设备名或 `did` 可通过这一限制，并且仍不能命中 `deny`。
- `run_scene` 执行的是米家 App 中预设的动作，**不受单设备白名单或黑名单限制**。不需要场景时设置 `allow_scenes = false`。`run_action` 不开放小爱音箱的 `execute-text-directive` 动作。
- `enabled`、`allow_dangerous` 和 `allow_scenes` 必须是无引号的 TOML 布尔值；`allow` 和 `deny` 必须是字符串数组。类型错误时服务拒绝启动。
- 属性写入会逐项核对回执。`code=1` 只表示网关收到指令，不能确认设备已执行；如果回执缺失或不匹配，也可能已有部分属性改变。请先回读，不要直接重试。下发结果与安全规则拒绝记录在状态目录的 `audit.log`（JSON Lines）中。

## 工具速查

| 工具 | 用途 |
| --- | --- |
| `auth_status`、`login`、`login_status` | 查看凭证状态、发起扫码、查询登录进度 |
| `list_homes`、`list_devices`、`list_scenes` | 查看家庭、房间、设备及手动场景 |
| `refresh_devices` | 强制刷新目录；在米家 App 中新增或改名后使用 |
| `get_home_snapshot` | 按家庭、房间批量读取设备状态；`full=true` 读取全部可读属性 |
| `get_device_status`、`get_device_capabilities` | 查看单设备当前值，以及 MIoT 规格中的属性、取值范围和动作 |
| `control_device` | 批量设置开关、亮度、色温、目标温度、模式、风速或窗帘位置 |
| `set_property`、`run_action` | 设置指定可写属性，或执行设备支持的动作 |
| `run_scene` | 按名称或 `scene_id` 执行手动场景 |

设备类工具支持按设备名或 `did` 定位；重名时用 `room` 参数缩小范围。如果仍匹配到多个候选，服务会返回候选而不是擅自选一个。

## 配置参考

完整默认值见 [`config.example.toml`](config.example.toml)。`[server]` 中，`default_home` 可按名称限定家庭（默认留空，不限定），`cache_ttl` 控制家庭、设备、场景目录的缓存时长（默认 300 秒），`auth_path` 可指定凭证文件。

| 环境变量 | 作用 | 未设置时 |
| --- | --- | --- |
| `MIJIA_MCP_STATE_DIR` | 状态目录，存放配置、规格缓存、二维码及审计日志 | `~/.config/mijia-mcp` |
| `MIJIA_MCP_CONFIG` | 指定 TOML 文件 | 状态目录下的 `config.toml` |
| `MIJIA_MCP_AUTH` | 指定凭证文件，优先于 `auth_path` | 先使用 `[server].auth_path`，再回退到 `~/.config/mijia-api/auth.json` |

## 已知限制

- 依赖非官方小米云端接口；网络、接口变更或风控都可能影响可用性。设备状态按需查询，不支持推送。
- 缺少 `spec_type` 的旧 miIO、部分红外及蓝牙/Zigbee 子设备可能无法读写。查询全屋状态时可检查 `attention`；共享设备可能没有房间信息。

## 开发与测试

`mijia_mcp/server.py` 注册 MCP 工具；同目录的 `auth.py` 处理登录与凭证，`devices.py` 管理目录与设备匹配，`control.py` 负责规格及批量读写，`safety.py` 实施控制规则与审计。

```bash
git clone https://github.com/hurole/mijia-mcp.git
cd mijia-mcp
uv sync --locked --python 3.12
uv run --locked python -m unittest discover -s tests -v
```

开发可用 `uv run --locked mijia-mcp` 启动服务。已有客户端也可以继续用 `.venv/bin/python` 启动仓库根目录的 `server.py`。项目要求 Python 3.11+；依赖用 `uv add` / `uv remove` 管理，变更后一起提交 `pyproject.toml` 和 `uv.lock`。

测试覆盖配置校验、控制回执和真实 stdio 握手，使用临时配置与模拟 API，不需要米家凭证，也不会操作真实设备。服务日志写入 stderr，stdout 保留给 MCP 协议。

## 许可证

项目采用 [GPL-3.0-or-later](https://www.gnu.org/licenses/gpl-3.0.html)，依赖 `mijiaAPI`（GPL-3.0）。这是社区项目，与小米官方无关。
