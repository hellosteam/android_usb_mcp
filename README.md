# Android USB MCP

[English](#english) · [简体中文](#简体中文) · [Configuration 配置](#configuration-配置) · [Tools 工具](#tools-工具) · [Guide 使用指南](docs/usage.md)

![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB)
![MCP stdio](https://img.shields.io/badge/MCP-stdio-24292f)
![scrcpy 5.1 for Windows x64](https://img.shields.io/badge/Windows_x64-scrcpy_5.1_included-16794B)

Let an MCP client see and control an authorized Android phone over USB. Find UI elements, enter text in Chinese, perform multi-touch gestures and watch the phone in scrcpy.

让支持 MCP 的 AI 通过 USB 查看并操作已授权的安卓手机。可以查找控件、输入中文、执行多指手势，还能用 scrcpy 在电脑上实时观看。

## English

This local [Model Context Protocol](https://modelcontextprotocol.io/) server exposes **25 MCP tools** over standard input and output. It selects physical USB devices reported by ADB and ignores wireless connections and emulators.

- **Observe** with a UI tree, cropped screenshots or a burst of timestamped frames. Wait for a control to appear or an animation to settle.
- **Interact** with taps, drags, pinches, rotation and up to five independent touch paths. Insert Unicode text without installing a keyboard.
- **Stay connected** across calls with an idle heartbeat and automatic reconnection to the same phone. After a disconnect, inspect the screen before continuing. The server never replays interrupted input.
- **Watch** in a separate scrcpy window. It starts in view-only mode with audio and automatic clipboard sync disabled. The AI gets images through tool calls.

### Quick start

Use Python 3.11+ and [uv](https://docs.astral.sh/uv/getting-started/installation/). **The Windows x64 bundle includes ADB and scrcpy 5.1** in the [official archive](vendor/README.md). On macOS or Linux, install native `adb` and `scrcpy` on `PATH` and use `.venv/bin/python` below.

```powershell
git clone https://github.com/hellosteam/android_usb_mcp.git
cd android_usb_mcp
uv sync --frozen
.\.venv\Scripts\python.exe check.py --offline
```

1. The offline check should report ADB, scrcpy and 25 tools. It runs without a phone.
2. Enable [USB debugging](https://developer.android.com/tools/adb#Enabling), connect a data cable, unlock the phone and approve the computer. Run `.\.venv\Scripts\python.exe check.py` and look for `device`. With several phones, append `--serial SERIAL`.
3. [Configure your MCP client](#configuration-配置), restart it and try the prompt below. Tool descriptions and diagnostic messages are mainly in Chinese.

> List the USB phones. If exactly one is authorized and unlocked, open Settings and search for “显示”. Summarize the results, clear the search and return home without changing any settings.

Only use a device you have permission to control. Screenshots and UI text can reach your model provider through the client. Keep credentials and verification codes out of prompts and confirm consequential actions such as purchases or sending messages.

[Examples and session recovery](docs/usage.md) · [Troubleshooting](docs/usage.md#troubleshooting-排错) · [Development](#development-开发)

## 简体中文

这是一个通过标准输入输出（stdio）运行的本地 [MCP](https://modelcontextprotocol.io/) 服务，提供 **25 个 MCP 工具**。服务仅选择 ADB 标记为 USB 连接的实体设备，忽略无线调试和模拟器。

- **观察界面**。读取控件树、截取局部画面或连续采样多帧，等待控件出现或动画结束。
- **执行操作**。支持点击、拖动、双指缩放与旋转，最多可编排五指独立轨迹。输入中文无需另装手机输入法。
- **保持连接**。多次调用共用带心跳的控制会话，断线后自动重连原手机。中断的输入不会重放，继续操作前须重新观察界面。
- **同步观看**。可单独打开 scrcpy 窗口，默认只读，关闭音频和自动剪贴板同步。AI 通过工具按需获取画面。

### 快速开始

准备 Python 3.11 或更高版本和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。**Windows x64 已内置 ADB 和 scrcpy 5.1**，详见[发行包说明](vendor/README.md)。macOS 或 Linux 需在 `PATH` 中提供原生 `adb` 和 `scrcpy`，并将下方的 Python 路径改为 `.venv/bin/python`。

```powershell
git clone https://github.com/hellosteam/android_usb_mcp.git
cd android_usb_mcp
uv sync --frozen
.\.venv\Scripts\python.exe check.py --offline
```

1. 离线检查无需连接手机。通过后可看到 ADB、scrcpy 版本以及 25 个工具。
2. 在手机上开启 [USB 调试](https://developer.android.com/tools/adb#Enabling)，用数据线连接电脑，解锁并接受调试授权。运行 `.\.venv\Scripts\python.exe check.py`，确认状态为 `device`。多台手机时追加 `--serial 序列号`。
3. [配置 MCP 客户端](#configuration-配置)并重启客户端，随后可以直接用自然语言试用。

> 列出 USB 手机。如果只有一台且已授权、已解锁，打开系统设置，搜索“显示”，告诉我有哪些结果。不要修改任何设置，最后清空搜索并回到桌面。

仅在获授权的手机上使用。截图和控件文字可能经客户端发送给模型服务商。请勿提供密码或验证码，涉及付款、发送消息或删除数据时请先确认具体操作。

[操作示例与断线恢复](docs/usage.md) · [常见问题](docs/usage.md#troubleshooting-排错) · [开发与测试](#development-开发)

## Configuration 配置

**Replace both absolute paths** with your checkout location. Merge the appropriate entry into your existing config and restart the client. Keep the same server process running to reuse sessions.

**请替换示例中的两条绝对路径**，按客户端类型把对应条目合并到已有配置，避免重复添加同名服务。保存后重启客户端。长连接由同一个 MCP 服务进程持有。

### Codex

Edit `~/.codex/config.toml`. On Windows, the default path is `%USERPROFILE%\.codex\config.toml`.

编辑 `~/.codex/config.toml`，Windows 默认路径为 `%USERPROFILE%\.codex\config.toml`。

```toml
[mcp_servers.android-usb]
command = "C:/path/to/android_usb_mcp/.venv/Scripts/python.exe"
args = ["C:/path/to/android_usb_mcp/server.py"]
tool_timeout_sec = 90
```

### JSON clients / JSON 客户端

For clients that use `mcpServers`, see [mcp-config.example.json](mcp-config.example.json).

使用 `mcpServers` 的客户端可参考[配置模板](mcp-config.example.json)。

```json
{
  "mcpServers": {
    "android-usb": {
      "command": "C:/path/to/android_usb_mcp/.venv/Scripts/python.exe",
      "args": ["C:/path/to/android_usb_mcp/server.py"]
    }
  }
}
```

The client starts [server.py](server.py). Running it directly will wait for MCP requests on standard input. The Codex timeout applies to each call.

客户端会启动 [server.py](server.py)。直接执行时，程序会等待标准输入中的 MCP 请求。Codex 的超时参数限制单次调用的等待时间。

## Tools 工具

Start with `list_devices` → `device_info` → `start_session` → `read_ui` or `screenshot`. Verify the result after each action and finish with `stop_session`. A persistent session is optional for one-off tasks.

先选定手机并查看设备信息，连续操作时开启会话，读取控件或截图后再执行动作。每次操作后核对界面，结束时停止会话。单次操作可省略长连接。

| Tool | English | 简体中文 |
| --- | --- | --- |
| `list_devices` | List USB devices and their authorization state. | 列出 USB 手机、序列号、型号、状态和授权提示。 |
| `device_info` | Read Android version, foreground app, screen size and lock state. | 查询系统版本、屏幕尺寸、前台包名、当前 Activity 和锁屏状态。部分系统可能返回空值。 |
| `read_ui` | Find visible elements by selector and page through results. | 读取界面控件、文字、描述、ID、状态和原始像素坐标。支持 `selector`、`offset` 和 `limit`。 |
| `wait_for_element` | Wait for a matching element to appear or disappear. | 等待控件出现或消失，`gone=true` 表示等待消失。检查返回的 `matched`。 |
| `scroll_to_element` | Scroll until a target appears, the page repeats or the swipe limit is reached. | 向指定方向滚动查找控件，不点击。可用 `region` 限定手指区域。找到控件、重复页面或达到滑动上限时停止。 |
| `screenshot` | Return a full or cropped image with coordinate metadata and optional UI elements. | 返回 MCP 图片块、原始尺寸 `screen_size` 和预览坐标信息 `image_size`。可裁剪，`include_ui=true` 还会在截图后读取最多 50 个全屏控件。 |
| `capture_sequence` | Sample 2–6 JPEG frames with device timestamps over up to 6 seconds. | 依次返回 2–6 帧 JPEG 图片及手机上的实际采样时间 `timestamps_ms`，采样跨度至多 6 秒。 |
| `wait_for_screen` | Wait for visible change or stability and return the last frame. | 等画面变化或稳定，超时仍返回末帧和 `matched=false`。 |
| `tap_element` | Locate a matching element again and tap its center. Use a zero-based `index` for duplicates. | 重新读取当前页面，按文字、描述或完整 ID 点击目标。多个匹配项需明确指定从 0 开始的 `index`。 |
| `tap` | Tap or hold a point for `duration_ms`. | 点击 `x,y`。传 `duration_ms=800` 可长按。 |
| `swipe` | Swipe between two points with a given duration. | 从 `x1,y1` 滑至 `x2,y2`，可设置 `duration_ms`。 |
| `press_key` | Send a key such as `BACK`, `HOME` or `ENTER`. | 发送 `BACK`、`HOME`、`ENTER`、`APP_SWITCH`、`WAKEUP` 等按键。 |
| `input_text` | Insert or replace Unicode text in a focused field, or simulate ASCII key presses. | 先点输入框。`insert` 在光标处插入，`replace` 替换全部，使用空串可清空。`keys` 适合模拟英文按键。 |
| `perform_actions` | Run a sequence of up to 24 steps, including multi-touch gestures, inside one app. | 在同一应用内依次执行控件定位、等待、按键、中文输入和多指手势，默认返回末帧。 |
| `stop_actions` | Request cancellation of an active sequence, wait, scroll, capture or session startup. | 请求中止正在进行的组合动作、滚动、等待、连续采样或会话启动。已完成的动作无法撤销。 |
| `list_apps` | Find installed packages. Use `include_system=true` for system apps. | 按包名子串 `keyword` 查找应用，查系统应用加 `include_system=true`。 |
| `launch_app` | Open an app by package name. | 按 `package` 启动应用主界面，例如 `com.android.settings`。 |
| `open_url` | Open an HTTP or HTTPS link on the phone. | 通过手机浏览器或已关联的应用打开 HTTP 或 HTTPS 网址。 |
| `system_panel` | Show notifications, quick settings or recent apps, or collapse the shade. | `notifications` 打开通知栏，`quick_settings` 打开快捷设置，`collapse` 收起状态栏，`recents` 查看最近任务。 |
| `start_session` | Open or reuse a persistent USB control session. | 建立带心跳和自动重连的 USB 长连接，支持设置 `heartbeat_seconds`。 |
| `session_status` | Inspect heartbeats, reconnections and whether a new observation is required. | 查看在线设备、心跳耗时、重连进度、断开原因和输入保护状态。 |
| `stop_session` | Close a session and stop retries, even while the phone is disconnected. | 停止心跳、自动重连和控制进程，手机断开后也可以调用。 |
| `start_mirror` | Open scrcpy in view-only mode by default. Set `control=true` for keyboard and mouse input. | 打开 scrcpy，默认只读、无音频、关闭自动剪贴板同步。需要键鼠操作时传 `control=true`。 |
| `mirror_status` | List scrcpy windows started by this server. | 列出当前 MCP 进程打开的投屏窗口。 |
| `stop_mirror` | Close the selected phone’s mirror managed by this server. | 关闭本进程为指定手机打开的投屏。手机断开后也可以调用。 |

## Development 开发

Run the checks below without connecting a phone. With a JDK on `PATH` or `JAVA_HOME` set, the suite also exercises gesture timing and cancellation on the JVM.

以下检查无需连接手机。设置 `JAVA_HOME` 或将 JDK 加入 `PATH` 后，测试还会通过 JVM 验证手势时序与取消逻辑。

```sh
uv run --frozen pytest -q
uv run --frozen ruff check .
uv run --frozen ruff format --check .
```

The [Android helpers](helper/) ship as source and compiled DEX files. To rebuild them, set `JAVA_HOME` and `ANDROID_HOME`, install Android SDK Platform 35 and Build Tools 34.0.0, then run `uv run --frozen python helper/build.py`.

[手机端辅助程序](helper/)已包含源码和 DEX 文件。若需重新构建，设置 `JAVA_HOME` 和 `ANDROID_HOME`，准备 Android SDK Platform 35 与 Build Tools 34.0.0，再运行 `uv run --frozen python helper/build.py`。

## Support 支持

Maintained by [@hellosteam](https://github.com/hellosteam). [Open an issue](https://github.com/hellosteam/android_usb_mcp/issues) with your OS, Android version, MCP client and steps to reproduce. Remove device serials, personal paths and private screen content.

由 [@hellosteam](https://github.com/hellosteam) 维护。请在 [Issues](https://github.com/hellosteam/android_usb_mcp/issues) 中提供电脑系统、安卓版本、MCP 客户端及复现步骤。提交前请移除手机序列号、本机路径和私人屏幕内容。

See [third-party notices](vendor/README.md) for the bundled scrcpy archive and its [Apache 2.0 license](vendor/LICENSE-scrcpy.txt). This repository has no separate project license.

内置 scrcpy 的来源和 [Apache 2.0 许可证](vendor/LICENSE-scrcpy.txt)见[第三方说明](vendor/README.md)。本项目尚未单独指定许可证。
