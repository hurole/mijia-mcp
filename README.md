# mijia-mcp

**English** | [简体中文](README.zh-CN.md)

![Python](https://img.shields.io/badge/python-3.10%2B-3776AB)
![MCP](https://img.shields.io/badge/MCP-FastMCP-5B4B8A)
![License](https://img.shields.io/badge/license-GPL--3.0--or--later-blue)

An agent-friendly [Model Context Protocol](https://modelcontextprotocol.io/) (MCP) server for controlling Xiaomi Mi Home (米家) smart-home devices. AI agents can discover devices by room and name, inspect their state in bulk, and control them using the same device names shown in the Mi Home app — without dealing with raw `did`, `siid`, or `piid` identifiers.

Built on [`mijiaAPI`](https://github.com/Do1e/mijia-api) and FastMCP, and designed to work with Hermes Agent, Claude Code, Cursor, or any MCP-compatible client.

## Features

- **QR-code login** — authorize through the Mi Home app; no password or 2FA handling. `login` returns a QR image and a local HTML page, and `login_status` reports progress.
- **Human-friendly device resolution** — resolve by `did`, exact name, `room + name`, containment, or character-bigram similarity. Ambiguous matches return a candidate list instead of guessing.
- **Fast, batched control** — `control_device` sets power, brightness, color temperature, target temperature, mode, fan level, and cover position in a single batched request. `get_home_snapshot` reads whole-home state grouped by home and room.
- **Capability-aware validation** — properties, ranges, enums, and actions come from [MIoT specs](https://miot-spec.org/) and are cached on disk and in memory. Writes are validated for type, range, step, and enum values; enum names such as `cool` or `制冷` are accepted and mapped to numbers.
- **Safety gate** — read-only by default; deny rules beat allow rules; locks, cameras, gas/water valves, and safes get extra protection; an audit log records every write attempt (including denied ones).
- **Caching and graceful degradation** — home/device/scene catalogs are cached (300 s by default); failed devices are reported in a snapshot `attention` list without breaking the rest.

## How it works

```text
Mi Home App (QR scan)
        │
        ▼
auth.json (passToken / serviceToken / ssecurity)
        │
        ▼
mijia-mcp (FastMCP, stdio) ──► Xiaomi cloud ──► Mi Home devices
        │
        ▼
Agent (MCP tools)
```

Authentication uses the Mi Home account's cloud credentials managed by `mijiaAPI`. Control goes through Xiaomi's cloud API, so commands are applied within seconds and state is read on demand (polling, not push).

## Project structure

| File | Responsibility |
|---|---|
| `server.py` | FastMCP instance, 14 tool definitions, uniform error handling, `main()` |
| `auth.py` | Credential loading, token refresh, QR-login state machine |
| `devices.py` | Home/room/device/scene catalog cache and name resolver |
| `control.py` | MIoT specs, value coercion, batched reads/writes, scenes, snapshots |
| `safety.py` | Read-only gate, allow/deny lists, dangerous-device rules, audit log |
| `config.py` | TOML config loader (creates safe defaults on first run) |
| `errors.py` | Shared error types |
| `config.example.toml` | Example configuration |
| `pyproject.toml`, `requirements.txt` | Dependency metadata |

## Requirements

- Python **3.10+** (3.12 recommended)
- [uv](https://docs.astral.sh/uv/) (recommended) or pip
- A Xiaomi Mi Home account and the Mi Home app on your phone
- An MCP-compatible client

## Installation

```bash
git clone https://github.com/hurole/mijia-mcp.git
cd mijia-mcp

uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
```

Direct dependencies: `mijiaAPI[mcp]>=5.0.0`, `qrcode`, `pillow`.

## Configuration

On first start, the server creates `~/.config/mijia-mcp/config.toml` with safe defaults (control disabled).

Environment variable overrides:

| Variable | Purpose | Default |
|---|---|---|
| `MIJIA_MCP_STATE_DIR` | State directory (config, specs cache, audit log, QR files) | `~/.config/mijia-mcp` |
| `MIJIA_MCP_CONFIG` | Config file path | `$MIJIA_MCP_STATE_DIR/config.toml` |
| `MIJIA_MCP_AUTH` | Credential file path | `~/.config/mijia-api/auth.json` |

`[server]` section:

| Key | Default | Description |
|---|---|---|
| `default_home` | `""` | Lock to a home by name; empty means all homes |
| `cache_ttl` | `300` | Catalog cache lifetime in seconds |
| `auth_path` | `~/.config/mijia-api/auth.json` | Credential file path (shared with `mijiaAPI`) |

`[control]` section:

| Key | Default | Description |
|---|---|---|
| `enabled` | `false` | Enable write operations; `false` keeps the server read-only |
| `allow` | `[]` | Device allowlist. Empty means all non-dangerous devices. Supports `* ? []` globs matching name, did, model, category, room, and `room+name` |
| `deny` | `["*摄像头*", "*门锁*", "*燃气*", "*水阀*"]` | Denylist; always evaluated before allow and dangerous-device checks |
| `allow_dangerous` | `false` | Allow dangerous devices. When `false`, an exact device name or did in `allow` is required (wildcards do not count) |
| `allow_scenes` | `true` | Allow `run_scene`; scene content is defined in the Mi Home app and is not filtered by device `allow`/`deny` |

To enable control, set `enabled = true` in `[control]` and **restart the MCP server**.

## Authentication

1. Call the `login` tool. It creates a QR code and returns:
   - `qr_image` — local path to a PNG (mode 600)
   - `qr_page` — self-contained local HTML page with the QR
   - `login_url`, `qr_image_url`, `expires_in_seconds` (about 120)
2. Scan the QR code with the Mi Home app.
3. Call `login_status` until it reports `success`.

Credentials are stored by default at `~/.config/mijia-api/auth.json` (shared with the `mijiaAPI` CLI) and the file mode is tightened to `600` after login. The token typically lasts about 30 days; the server attempts silent refresh, and when that fails a new `login` scan is required. Existing valid credentials are reused or refreshed without prompting.

## Connect an MCP client

stdio configuration (adjust paths):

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

For Hermes Agent, the equivalent non-interactive setup is:

```bash
hermes config set mcp_servers.mijia.command /path/to/mijia-mcp/.venv/bin/python
hermes config set mcp_servers.mijia.args '["/path/to/mijia-mcp/server.py"]'
```

Start a new session or reload MCP servers in the client after changing config. To run the server standalone:

```bash
/path/to/mijia-mcp/.venv/bin/python /path/to/mijia-mcp/server.py
```

The server uses stdio transport. All logs go to stderr; stdout is reserved for MCP traffic.

## Tools

| Tool | Mode | Description |
|---|---|---|
| `auth_status` | read | Credential path, availability, expiration, last login status |
| `login` | auth | Start QR-code login; returns QR image/page paths |
| `login_status` | read | Poll login state: `idle` / `pending` / `success` / `error` |
| `list_homes` | read | List homes and rooms with device counts |
| `list_devices` | read | List devices; optional `room`, `home`, `online_only` filters |
| `refresh_devices` | read | Force-refresh the home/device/scene cache |
| `list_scenes` | read | List manual scenes; optional `home` filter |
| `get_device_status` | read | Read all readable properties of one device plus writable properties and action names |
| `get_device_capabilities` | read | Full property/range/enum/action definitions from the MIoT spec |
| `get_home_snapshot` | read | Whole-home state grouped by home and room; `full=true` reads all readable properties |
| `control_device` | control | Set `power`, `brightness`, `color_temperature`, `target_temperature`, `mode`, `fan_level`, `cover_position` in one request |
| `set_property` | control | Set any writable property; enums accept text or numbers |
| `run_action` | control | Execute a device action such as `toggle` |
| `run_scene` | control | Execute a manual scene by name or `scene_id` |

Typical flow: `login` → scan with the Mi Home app → `login_status` → `list_devices` / `get_home_snapshot` → `control_device` / `set_property`.

Example agent calls (device names are the ones configured in your Mi Home app):

```text
get_home_snapshot()
get_device_status(device="Bedroom Lamp", room="Bedroom")
control_device(device="Bedroom Lamp", brightness=30, power=true)
set_property(device="Living Room AC", property_name="mode", value="cool")
```

Every tool returns a JSON object: `{"ok": true, ...}` on success or `{"ok": false, "error": "..."}` on failure.

## Safety

- **Read-only by default** — `[control] enabled = false` blocks all control tools and `run_scene` with a message explaining how to enable them.
- **Deny beats allow** — denylist rules are checked first, then the dangerous-device gate, then the allowlist.
- **Dangerous devices** — detected by model/category tokens (`lock`, `camera`, `valve`, `gas`, `safe`, `doorbell`) and name keywords (门锁, 智能锁, 摄像头, 摄像, 监控, 燃气, 水阀, 阀门, 保险箱). With `allow_dangerous = false`, only an exact device name or `did` in `allow` lets them through.
- **Blocked actions** — `execute-text-directive` (speaker natural-language commands that can reach every device) is always refused by `run_action`.
- **Audit log** — `~/.config/mijia-mcp/audit.log` in JSON Lines format records timestamp, action, device metadata, detail, allowed flag, and result/reason for every write attempt.
- **Scenes** — `run_scene` is not constrained by device allow/deny lists; gate it with `enabled` and `allow_scenes` and manage scene contents in the Mi Home app.

## Performance notes

- Device, home, and scene catalogs are cached in memory for 300 seconds; call `refresh_devices` after renaming or adding devices.
- `get_home_snapshot` reads a compact set of core properties (power, brightness, color temperature, temperature/humidity, mode, position, etc.) and batches requests across devices. Use `full=true` for all readable properties (slower and larger).
- MIoT specs are downloaded from `miot-spec.org` on first use and cached under `~/.config/mijia-mcp/specs/`; the first query for a model is slower.
- Control runs through Xiaomi's cloud API: commands propagate within seconds, there is no push channel, and state is read on demand.

## Known limitations

- Built on an unofficial, reverse-engineered cloud API through `mijiaAPI`; upstream API or risk-control changes may break it without notice.
- Credentials expire after about 30 days and require a new QR scan.
- Devices without `spec_type` (legacy miIO devices) are unsupported. IR remote sub-devices and some Bluetooth/Zigbee sub-devices may lack specs or control support; failures are listed in the snapshot's `attention` array.
- Shared devices are grouped under "共享设备 / 共享" and may lack room information.
- `run_scene` bypasses per-device allow/deny rules (see Safety).
- No automated test suite is included yet; offline smoke checks were run during development.

## Contributing

Issues and pull requests are welcome. Please keep changes focused, preserve the default read-only safety posture, and describe how you verified behavior. By contributing, you agree that your contributions are licensed under the same license as this project.

## License

This project is licensed under [GPL-3.0-or-later](https://www.gnu.org/licenses/gpl-3.0.html). It depends on `mijiaAPI`, which is licensed under GPL-3.0; if you distribute this project or a modified version, you must comply with GPL-3.0.

This is a community project and is not affiliated with or endorsed by Xiaomi. Use at your own risk.

## Acknowledgements

- [`Do1e/mijia-api`](https://github.com/Do1e/mijia-api) — Mi Home authentication, cloud API access, and MIoT spec handling.
- [FastMCP](https://gofastmcp.com/) and the MCP ecosystem for the server framework.
- [miot-spec.org](https://miot-spec.org/) for the public device specification data.
- The Mi Home community projects whose agent-facing tool design informed this work.
