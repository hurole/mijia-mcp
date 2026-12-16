# mijia-mcp

面向 AI Agent 的米家（Mi Home）设备控制 MCP 服务。基于 [`Do1e/mijia-api`](https://github.com/Do1e/mijia-api)（v5）与 FastMCP，通过米家 App 扫码授权后，让 Agent 用“卧室台灯”“客厅空调”这样的自然语言名称快速查看状态、控制设备。

## 特性

- **扫码登录**：调用 `login` 生成二维码（PNG + 本地 HTML 页），米家 App 扫码即可，不需用户名密码；`login_status` 查询结果。
- **面向 Agent 的工具语义**：不用接触 `did` / `siid` / `piid`。设备名支持“房间+设备名”模糊匹配；匹配到多个会返回候选列表供 Agent 追问。
- **快速控制**：`control_device` 一次调用可同时改开关、亮度、色温、目标温度、模式、风速、窗帘位置，合并成一次批量请求。`get_home_snapshot` 一调用按家庭/房间拉取全屋状态。
- **安全闸**：默认只读；可配置白/黑名单；锁、摄像头、燃气阀、水阀、保险箱等危险设备额外拦截；所有写操作（含被拒）写审计日志。
- **能力自描述**：属性、读写权限、范围、枚举含义与动作来自 MIoT 规格（`miot-spec.org`），磁盘缓存，不逐个型号写死。
- **缓存**：家庭/设备/场景列表内存缓存（默认 300 秒）；设备状态批量读取并优雅降级。

## 目录结构

```
mijia-mcp/
  server.py            # MCP 入口与 14 个工具
  auth.py              # 凭证加载 / token 刷新 / 二维码登录状态机
  devices.py           # 家庭-房间-设备目录、缓存、名称解析
  control.py           # MIoT 规格、属性校验与批量读写、场景执行
  safety.py            # 只读/白黑名单/危险设备闸/审计日志
  config.py            # TOML 配置加载（首次运行自动生成）
  errors.py            # 异常类型
  config.example.toml  # 配置示例
  pyproject.toml / requirements.txt
  README.md
```

## 安装

要求 Python >= 3.10，推荐 uv：

```bash
cd /root/workspace/mijia-mcp
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
```

依赖：`mijiaAPI[mcp]>=5.0.0`、`qrcode`、`pillow`。

## 首次配置与登录

1. 首次启动时会在 `~/.config/mijia-mcp/` 自动生成 `config.toml`（默认只读）。
2. 启动 MCP 服务后调用 `login` 工具，返回：
   - `qr_image`：二维码 PNG 本地路径（权限 600）
   - `qr_page`：可直接用浏览器打开的本地 HTML 页面
   - `login_url` / `qr_image_url`
3. 让用户用米家 App 扫描（二维码约 2 分钟有效）。
4. 调用 `login_status`，`status=success` 后即可使用其他工具。

凭证默认保存在 `~/.config/mijia-api/auth.json`（与 mijiaAPI 共用），有效期约一个月，过期后重新 `login` 扫码。登录成功会尝试把凭证文件权限设为 600。

要让 Agent 能控制设备，编辑 `~/.config/mijia-mcp/config.toml`：

```toml
[control]
enabled = true
```

改完后**重启 MCP 服务**生效。

## 配置项

配置文件路径：`$MIJIA_MCP_CONFIG`，默认 `~/.config/mijia-mcp/config.toml`。环境变量 `MIJIA_MCP_STATE_DIR`（状态目录）、`MIJIA_MCP_AUTH`（认证文件路径）可覆盖默认值。

`[server]`

| 字段 | 默认 | 说明 |
|---|---|---|
| `default_home` | `""` | 锁定默认家庭名；留空表示所有家庭 |
| `cache_ttl` | `300` | 设备/家庭/场景列表缓存秒数 |
| `auth_path` | `~/.config/mijia-api/auth.json` | 认证文件路径 |

`[control]`

| 字段 | 默认 | 说明 |
|---|---|---|
| `enabled` | `false` | 是否允许写操作；false = 只读 |
| `allow` | `[]` | 设备白名单；空 = 除黑名单/危险设备外全部允许。支持 `* ? []` 通配，例如 `"客厅*"`；匹配设备名、did、model、category、房间、`房间+设备名` |
| `deny` | `["*摄像头*", "*门锁*", "*燃气*", "*水阀*"]` | 黑名单，始终优先于白名单 |
| `allow_dangerous` | `false` | true 时允许危险设备（仍受 deny 约束）。false 时必须在 `allow` 中写**精确**设备名或 did 才放行危险设备（通配符不算） |
| `allow_scenes` | `true` | 是否允许 `run_scene`。场景内容在米家 App 定义，不受设备 `allow`/`deny` 约束 |

## 工具列表

| 工具 | 类型 | 说明 |
|---|---|---|
| `auth_status` | 只读 | 凭证状态、是否可用、上一次登录进度 |
| `login` | 写（登录） | 发起扫码登录，返回二维码路径/页面 |
| `login_status` | 只读 | 查询扫码登录结果（idle/pending/success/error） |
| `list_homes` | 只读 | 家庭与房间（含设备数量） |
| `list_devices` | 只读 | 设备列表，可按 `room` / `home` / `online_only` 过滤 |
| `refresh_devices` | 只读 | 强制刷新家庭/设备/场景缓存 |
| `list_scenes` | 只读 | 列出手动场景 |
| `get_device_status` | 只读 | 单设备全部可读属性（批量请求）+ 可写属性/动作名 |
| `get_device_capabilities` | 只读 | 设备属性/范围/枚举值/动作定义（来自 MIoT 规格） |
| `get_home_snapshot` | 只读 | 全屋状态快照，按家庭/房间分组；`full=true` 读全部可读属性 |
| `control_device` | 控制 | 一次设置 `power`/`brightness`/`color_temperature`/`target_temperature`/`mode`/`fan_level`/`cover_position` |
| `set_property` | 控制 | 设置任意可写属性；枚举可传数字或文本 |
| `run_action` | 控制 | 执行设备动作（如 `toggle`） |
| `run_scene` | 控制 | 执行米家手动场景 |

典型流程：`login` → 用户扫码 → `login_status` → `list_devices` / `get_home_snapshot` → `control_device`。

## 接入 MCP 客户端

通用 stdio 配置（路径按实际部署调整）：

```json
{
  "mcpServers": {
    "mijia": {
      "command": "/root/workspace/mijia-mcp/.venv/bin/python",
      "args": ["/root/workspace/mijia-mcp/server.py"],
      "env": {}
    }
  }
}
```

Hermes 可在 MCP 设置/连接管理中添加同样的 stdio 命令与参数。单独运行服务：

```bash
/root/workspace/mijia-mcp/.venv/bin/python /root/workspace/mijia-mcp/server.py
```

服务使用 stdio 传输，日志全部写 stderr，不会污染 MCP 协议输出。

## 安全机制

- **默认只读**：`[control] enabled=false` 时所有控制工具与 `run_scene` 被拦截，并提示如何开启。
- **黑名单优先**：`deny` 永远先于 `allow` 与危险设备判断。
- **危险设备**：模型/分类包含 `lock`、`camera`、`valve`、`gas`、`safe`、`doorbell`，或名称包含 门锁、智能锁、摄像头、摄像、监控、燃气、水阀、阀门、保险箱。关闭 `allow_dangerous` 时必须在 `allow` 中写精确设备名或 did 才放行，通配符无效。
- **禁用动作**：`execute-text-directive`（小爱音箱自然语言指令，可触达全屋设备）在 `run_action` 中始终被拒绝。
- **审计日志**：`~/.config/mijia-mcp/audit.log`，JSONL，每次写操作（成功、失败、被拒）记录时间、动作、设备、参数、结果/原因。
- 场景不受设备白/黑名单约束，请自行控制米家 App 中手动场景的内容。

## 性能说明

- 列表（家庭/设备/场景）缓存 300 秒，可用 `refresh_devices` 强制刷新。
- `get_home_snapshot` 默认只读常用核心属性（开关、亮度、色温、温湿度、模式、位置等），跨设备合并批量请求；首次查询某型号设备会从 `miot-spec.org` 拉取规格并缓存到 `~/.config/mijia-mcp/specs/`，因此首轮会慢一些。
- 控制走小米云端接口，指令生效为秒级延迟，没有推送；快照是主动拉取。

## 已知限制

- 基于非官方逆向的云端接口（`mijiaAPI`），接口或风控策略可能变化；凭证约一个月过期需重扫。
- 不支持缺少 `spec_type` 的旧版 miIO 设备；红外遥控子设备、部分蓝牙/Zigbee 子设备可能取不到规格或不支持控制，失败设备会进入快照的 `attention` 列表，不影响其他设备。
- 共享设备归属于“共享设备/共享”分组，房间信息可能缺失。
- 当前仓库尚未包含正式测试套件（离线冒烟验证在开发环境完成），后续补充。

## 许可

本项目以 GPL-3.0-or-later 发布（依赖的 `mijiaAPI` 为 GPL-3.0）。仅供个人学习与自用。
