# mijia-mcp

[English](README.md) | **简体中文**

![Python](https://img.shields.io/badge/python-3.10%2B-3776AB)
![MCP](https://img.shields.io/badge/MCP-FastMCP-5B4B8A)
![License](https://img.shields.io/badge/license-GPL--3.0--or--later-blue)

面向 AI Agent 的[模型上下文协议（MCP）](https://modelcontextprotocol.io/)服务，用于控制小米米家（Mi Home）智能设备。Agent 可以直接用米家 App 里显示的设备名称按房间查找、批量读取状态并控制设备，不需要接触底层的 `did`、`siid`、`piid`。

基于 [`mijiaAPI`](https://github.com/Do1e/mijia-api) 与 FastMCP，适配 Hermes Agent、Claude Code、Cursor 等任何兼容 MCP 的客户端。

## 功能特性

- **扫码登录**：通过米家 App 扫码授权，不处理密码和 2FA。「login」返回二维码图片与本地 HTML 页面，「login_status」查询登录进度。
- **自然名称解析**：支持 `did`、精确名称、`房间+名称`、包含匹配以及字符二元组相似度；匹配到多个设备时返回候选列表，不盲目选择。
- **快速批量控制**：「control_device」一次调用即可同时设置开关、亮度、色温、目标温度、模式、风速、窗帘位置，并合并成一次批量请求；「get_home_snapshot」按家庭、房间分组拉取全屋状态。
- **按能力校验**：属性、范围、枚举值与动作来自 [MIoT 规格](https://miot-spec.org/)，磁盘与内存双重缓存；写入前校验类型、范围、步长和枚举，支持传入枚举文本（如 `cool` 或 `制冷`）自动转成数值。
- **安全闸**：默认只读；黑名单始终优先于白名单；门锁、摄像头、燃气/水阀、保险箱等危险设备额外拦截；所有写操作（含被拒）写入审计日志。
- **缓存与降级**：家庭、设备、场景列表默认缓存 300 秒；部分设备规格或读取失败时进入快照「attention」列表，不影响其他设备。

## 工作原理

```text
米家 App（扫码）
        │
        ▼
auth.json（passToken / serviceToken / ssecurity）
        │
        ▼
mijia-mcp（FastMCP, stdio）──► 小米云端 ──► 米家设备
        │
        ▼
Agent（MCP 工具）
```

认证使用 `mijiaAPI` 维护的米家账号云端凭证。控制走小米云端接口，指令在秒级生效；状态按需主动读取（轮询，没有推送）。

## 项目结构

| 文件 | 职责 |
|---|---|
| `server.py` | FastMCP 实例、14 个工具定义、统一错误处理、`main()` |
| `auth.py` | 凭证加载、token 刷新、扫码登录状态机 |
| `devices.py` | 家庭/房间/设备/场景目录缓存与名称解析 |
| `control.py` | MIoT 规格、取值转换、批量读写、场景、全屋快照 |
| `safety.py` | 只读开关、白/黑名单、危险设备规则、审计日志 |
| `config.py` | TOML 配置加载（首次运行创建安全默认配置） |
| `errors.py` | 共享异常类型 |
| `config.example.toml` | 配置示例 |
| `pyproject.toml`、`requirements.txt` | 依赖声明 |

## 环境要求

- Python **3.10+**（推荐 3.12）
- [uv](https://docs.astral.sh/uv/)（推荐）或 pip
- 小米米家账号及手机上的米家 App
- 兼容 MCP 的客户端

## 安装

```bash
git clone https://github.com/hurole/mijia-mcp.git
cd mijia-mcp

uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
```

直接依赖：`mijiaAPI[mcp]>=5.0.0`、`qrcode`、`pillow`。

## 配置

首次启动时会在 `~/.config/mijia-mcp/config.toml` 自动生成安全默认配置（控制关闭）。

环境变量覆盖：

| 变量 | 作用 | 默认值 |
|---|---|---|
| `MIJIA_MCP_STATE_DIR` | 状态目录（配置、规格缓存、审计日志、二维码文件） | `~/.config/mijia-mcp` |
| `MIJIA_MCP_CONFIG` | 配置文件路径 | `$MIJIA_MCP_STATE_DIR/config.toml` |
| `MIJIA_MCP_AUTH` | 凭证文件路径 | `~/.config/mijia-api/auth.json` |

`[server]` 配置：

| 字段 | 默认 | 说明 |
|---|---|---|
| `default_home` | `""` | 按名称锁定默认家庭；留空表示全部家庭 |
| `cache_ttl` | `300` | 目录缓存秒数 |
| `auth_path` | `~/.config/mijia-api/auth.json` | 凭证文件路径（与 `mijiaAPI` 共用） |

`[control]` 配置：

| 字段 | 默认 | 说明 |
|---|---|---|
| `enabled` | `false` | 是否允许写操作；false 表示只读 |
| `allow` | `[]` | 白名单；空列表 = 除危险设备外全部允许。支持 `* ? []` 通配，匹配名称、did、model、category、房间以及 `房间+名称` |
| `deny` | `["*摄像头*", "*门锁*", "*燃气*", "*水阀*"]` | 黑名单，始终先于白名单和危险设备判断 |
| `allow_dangerous` | `false` | 是否允许危险设备；false 时必须在 `allow` 中精确写入设备名或 did（通配符无效） |
| `allow_scenes` | `true` | 是否允许执行 `run_scene`；场景内容定义在米家 App 中，不受设备黑白名单约束 |

开启控制：将 `[control]` 中的 `enabled` 改为 `true`，然后**重启 MCP 服务**。

## 认证登录

1. 调用 `login` 工具，生成二维码并返回：
   - `qr_image`：本地 PNG 路径（权限 600）
   - `qr_page`：可直接用浏览器打开的本地 HTML 页面
   - `login_url`、`qr_image_url`、`expires_in_seconds`（约 120 秒）
2. 用米家 App 扫描二维码。
3. 调用 `login_status` 直到状态为 `success`。

凭证默认保存在 `~/.config/mijia-api/auth.json`（与 `mijiaAPI` CLI 共用），登录成功后会尝试把文件权限设为 `600`。token 有效期约 30 天；服务会尝试静默刷新，失败后需要重新调用 `login` 扫码。已有有效凭证时会直接复用或刷新，不会重复要求扫码。

## 接入 MCP 客户端

stdio 配置示例（按实际路径修改）：

```json
{
  "mcpServers": {
    "mijia": {
      "command": "/path/to/mijia-mcp/.venv/bin/python",
      "args": ["/path/to/mijia-mcp/server.py"],
      "env": {}
    }
  }
}
```

Hermes Agent 可用下面的非交互方式写入配置：

```bash
hermes config set mcp_servers.mijia.command /path/to/mijia-mcp/.venv/bin/python
hermes config set mcp_servers.mijia.args '["/path/to/mijia-mcp/server.py"]'
```

修改配置后请新建会话或重载 MCP 服务。单独运行：

```bash
/path/to/mijia-mcp/.venv/bin/python /path/to/mijia-mcp/server.py
```

服务使用 stdio 传输，所有日志写 stderr，stdout 只用于 MCP 协议通信。

## 工具列表

| 工具 | 类型 | 说明 |
|---|---|---|
| `auth_status` | 只读 | 凭证路径、是否可用、过期时间、上一次登录状态 |
| `login` | 认证 | 发起扫码登录，返回二维码图片/页面路径 |
| `login_status` | 只读 | 查询登录状态：`idle` / `pending` / `success` / `error` |
| `list_homes` | 只读 | 列出家庭与房间及设备数量 |
| `list_devices` | 只读 | 列出设备，可按 `room`、`home`、`online_only` 过滤 |
| `refresh_devices` | 只读 | 强制刷新家庭/设备/场景缓存 |
| `list_scenes` | 只读 | 列出手动场景，可按 `home` 过滤 |
| `get_device_status` | 只读 | 批量读取单个设备全部可读属性，并返回可写属性与动作名 |
| `get_device_capabilities` | 只读 | 返回 MIoT 规格中的完整属性、范围、枚举值与动作定义 |
| `get_home_snapshot` | 只读 | 按家庭、房间分组的全屋状态；`full=true` 读取所有可读属性 |
| `control_device` | 控制 | 一次请求设置 `power`、`brightness`、`color_temperature`、`target_temperature`、`mode`、`fan_level`、`cover_position` |
| `set_property` | 控制 | 设置任意可写属性；枚举支持文本或数字 |
| `run_action` | 控制 | 执行设备动作，如 `toggle` |
| `run_scene` | 控制 | 按名称或 `scene_id` 执行手动场景 |

典型流程：`login` → 米家 App 扫码 → `login_status` → `list_devices` / `get_home_snapshot` → `control_device` / `set_property`。

Agent 调用示例（设备名以你米家 App 中的名称为准）：

```text
get_home_snapshot()
get_device_status(device="卧室台灯", room="卧室")
control_device(device="卧室台灯", brightness=30, power=true)
set_property(device="客厅空调", property_name="mode", value="制冷")
```

所有工具统一返回 JSON 对象：成功为 `{"ok": true, ...}`，失败为 `{"ok": false, "error": "..."}`。

## 安全机制

- **默认只读**：`[control] enabled = false` 时，所有控制工具和 `run_scene` 都会被拦截，并提示如何开启。
- **黑名单优先**：先检查 `deny`，再检查危险设备规则，最后检查 `allow`。
- **危险设备**：按型号/分类 token（`lock`、`camera`、`valve`、`gas`、`safe`、`doorbell`）和名称关键词（门锁、智能锁、摄像头、摄像、监控、燃气、水阀、阀门、保险箱）识别。`allow_dangerous = false` 时必须在 `allow` 中精确写入设备名或 `did` 才放行。
- **禁用动作**：`run_action` 始终拒绝 `execute-text-directive`（可触达全屋设备的小爱自然语言指令）。
- **审计日志**：`~/.config/mijia-mcp/audit.log`，JSON Lines 格式，记录每次写操作（成功、失败、被拒）的时间、动作、设备信息、参数、是否允许及原因/结果。
- **场景**：`run_scene` 不受设备黑白名单约束，由 `enabled` 与 `allow_scenes` 控制；场景内容请在米家 App 中自行管理。

## 性能说明

- 家庭、设备、场景目录在内存中缓存 300 秒；在米家 App 中改名或新增设备后可调用 `refresh_devices`。
- `get_home_snapshot` 默认只读取常用核心属性（开关、亮度、色温、温湿度、模式、位置等），并跨设备合并批量请求；`full=true` 读取全部可读属性，速度更慢、返回更大。
- MIoT 规格首次使用时从 `miot-spec.org` 下载，并缓存到 `~/.config/mijia-mcp/specs/`；某个型号首次查询会较慢。
- 控制通过小米云端接口执行：指令秒级生效，无推送通道，状态按需读取。

## 已知限制

- 基于 `mijiaAPI` 的非官方逆向云端接口；上游接口或风控策略变化可能导致失效，不提供可用性保证。
- 凭证约 30 天过期，过期后需要重新扫码登录。
- 不支持缺少 `spec_type` 的旧版 miIO 设备；红外遥控子设备以及部分蓝牙/Zigbee 子设备可能缺少规格或不支持控制，失败设备会进入快照的 `attention` 列表。
- 共享设备归入「共享设备 / 共享」分组，可能缺少房间信息。
- `run_scene` 不受单设备黑白名单约束（见安全机制）。
- 目前尚未包含自动化测试套件；开发期间进行过离线冒烟验证。

## 贡献

欢迎提交 Issue 和 Pull Request。请保持改动聚焦、保留默认只读的安全基线，并说明验证方式。贡献即表示你同意以本项目的许可证授权你的贡献。

## 许可证

本项目采用 [GPL-3.0-or-later](https://www.gnu.org/licenses/gpl-3.0.html) 许可。依赖的 `mijiaAPI` 为 GPL-3.0；分发本项目或修改版本时需遵守 GPL-3.0 条款。

本项目为社区项目，与小米官方无关，也未获小米认可；使用风险自负。

## 致谢

- [`Do1e/mijia-api`](https://github.com/Do1e/mijia-api)：米家认证、云端 API 访问与 MIoT 规格处理。
- [FastMCP](https://gofastmcp.com/) 与 MCP 生态提供的服务端框架。
- [miot-spec.org](https://miot-spec.org/) 提供的公开设备规格数据。
- 米家社区中在面向 Agent 的工具设计上带来启发的相关项目。
