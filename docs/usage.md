# Android USB MCP · Usage guide 使用指南

[README](../README.md) · [Checks 连接检查](#checks-连接检查) · [Sessions 长连接](#sessions-长连接) · [Coordinates 坐标](#coordinates-坐标) · [Gestures 手势](#gestures-手势) · [Troubleshooting 排错](#troubleshooting-排错)

## Checks 连接检查

Run these from the project directory after [setup](../README.md#english). Choose a single mode per invocation. Add `--serial SERIAL` when several devices are connected. On macOS and Linux replace `.\.venv\Scripts\python.exe` with `.venv/bin/python`.

[完成安装](../README.md#简体中文)后，在项目根目录按需选择以下命令。每次使用一种检查模式。多台手机时追加 `--serial 序列号`。macOS 或 Linux 将 Python 路径改为 `.venv/bin/python`。

```powershell
.\.venv\Scripts\python.exe check.py --offline
.\.venv\Scripts\python.exe check.py
.\.venv\Scripts\python.exe check.py --keepalive 120
.\.venv\Scripts\python.exe check.py --screen
.\.venv\Scripts\python.exe check.py --session
```

| Mode / 模式 | What it checks | 检查内容 |
| --- | --- | --- |
| `--offline` | Executables, DEX helpers and MCP startup. No phone required. | 校验本机工具、DEX 和 MCP 启动，无需手机。 |
| No flag / 无参数 | USB device list, Android version and screen dimensions. Look for `device`. | 列出 USB 手机、安卓版本与屏幕尺寸。授权正常时状态为 `device`。 |
| `--keepalive 120` | Check idle heartbeats for 120 seconds without reading the screen. | 检测 120 秒空闲心跳，不读取屏幕。 |
| `--screen` | Read UI elements and decode one screenshot in memory. | 读取控件树，在内存中解码一张截图。 |
| `--session` | Check the UI, screenshot and two frames in a temporary session. | 临时建立长连接，检查控件、截图与两帧连续采样。 |

The screen checks print counts and dimensions. They do not tap, type, print UI text or save images. The idle test accepts 20–3600 seconds, closes its session on exit and fails on a disconnect, reconnect or zero successful heartbeats. Large images and mirroring place more load on the cable than a heartbeat.

读屏检查只打印数量和尺寸，不点击、输入、打印控件文字或保存截图。空闲检查接受 20–3600 秒，结束时关闭测试会话。期间发生断线、重连或没有收到有效心跳时，命令返回非零退出码。大图和投屏比心跳更考验传输稳定性。

## Workflow 控制流程

1. Use `list_devices` and keep the same `serial` for every call. Check lock state, screen size and foreground package with `device_info`. For repeated use, call `start_session`.
2. Prefer `read_ui` for standard controls. Use `screenshot(include_ui=true)` for an image and up to 50 UI elements. For animated or custom views, try `capture_sequence` with a small `max_edge` or `region`.
3. Use `tap_element` for a single target. For a sequence, set `expected_package` in `perform_actions`, then inspect progress and the last frame. Start a new sequence after changing apps.
4. Wait for an element or a stable screen before continuing. Send normal requests in order. A client that supports concurrency can send `stop_actions` to the **same server process** while a tool runs.
5. Call `stop_session` when done. Manage the optional scrcpy window separately with `start_mirror` and `stop_mirror`.

1. 用 `list_devices` 确定手机，`device_info` 核对锁屏状态、前台包名和尺寸。连续使用时调用 `start_session`，单次调用可省略。
2. 普通应用优先用 `read_ui` 定位控件。需要同时看图时使用 `screenshot(include_ui=true)`。游戏或自绘页面可用 `capture_sequence` 看移动方向。USB 不稳定时，先用 `max_edge=320` 或 `region` 限定区域。
3. 用 `tap_element` 点击明确的目标。双击、多指或一组相关动作可用 `perform_actions`，指定 `expected_package`，检查返回的进度和末帧。涉及跨应用跳转时分组执行，每次重新观察。
4. 页面在加载时，可用 `wait_for_element` 等目标出现，或用 `wait_for_screen` 等画面稳定。一次只发一个普通工具请求。要中止动作，可由支持并发请求的客户端向**同一个 MCP 进程**调用 `stop_actions`。
5. 完成后调用 `stop_session`。投屏单独由 `start_mirror` 和 `stop_mirror` 管理。会话与投屏都不需要在手机上安装常驻应用。

The phone times gestures and frame sampling locally. Each following decision waits for a response and model inference. Latency varies with the model, USB link and device. The scrcpy window is for the person watching. The client receives images on demand.

手机按自身时钟执行每个手势和连续采样。MCP 客户端在收到结果后再做下一次决策，反应时间仍取决于 USB、手机和模型。scrcpy 的实时窗口供人观看，AI 通过工具按需获取画面。动态游戏中应先验证传输和时延。

> Start a session, sample three frames 250 ms apart, describe what moved, then stop the session. Do not touch the screen.

> 在这台手机上开启控制会话，间隔 250 毫秒采样 3 帧，看屏幕上哪些区域在动。只看画面，不点击。完成后结束会话。

## Sessions 长连接

Call `start_session` with `{}` for a single device or `{"serial":"SERIAL","heartbeat_seconds":15}`. One MCP server process reuses one control channel per phone. Calling it again updates the heartbeat interval. Restart the server after updating this project and open a new session.

在同一个 MCP 客户端会话中调用 `start_session`，参数为 `{"serial":"手机序列号","heartbeat_seconds":15}`。只连接一台手机时可以传 `{}`。每台手机仅使用一条控制通道，重复调用会复用现有通道并更新心跳间隔。未开启会话时保留原来的单次调用方式。 更新项目后请重启服务并重新开启会话。

- **Heartbeat.** After 15 idle seconds by default (adjustable from 5 to 60), a `ping` expects `PONG` within 4 seconds. Heartbeats yield to active operations. They never wake the phone, read the UI or send input. The phone helper exits after 90 seconds without messages.
- **Transport.** Input, gestures, UI reads, PNG/JPEG capture and sampling share the channel. Device enumeration, complete device info, app management and some panel actions still use host ADB. scrcpy runs independently.
- **Recovery.** After a lost channel, retry delays grow from 1 to 2, 4, 8 and then 15 seconds. The server checks that the original serial uniquely identifies an authorized USB device and verifies the transport again after the handshake. Reading the screen can trigger an earlier retry. Reconnecting requires a working cable and authorization.
- **Input protection.** An interrupted sequence stops. Reconnecting never resends previous actions. When `requires_observation` is true, get a fresh `screenshot`, `read_ui`, `capture_sequence` or `wait_for_screen` result before continuing. Checking session status alone keeps the protection in place.
- **Shutdown.** `stop_session` stops reconnection even if the phone has been unplugged. `stop_actions` only requests cancellation of the action in progress. Exiting the server closes its sessions.

- **保持在线**。默认在空闲约 15 秒后发送一次 `ping`，间隔可设为 5–60 秒。手机只回复 `PONG`，不会读取界面、点亮屏幕或输入。正在执行操作时心跳会让出通道。只要 MCP 进程仍在运行且心跳正常，长时间不操作也能保持会话。手机端保留 90 秒无消息自动退出机制，在电脑休眠、进程异常退出等情况下清理临时程序。
- **共用通道**。点击、长按、滑动、按键、三种文字输入、控件读取、JPEG 和 PNG 截图、连续采样及组合动作都经过这条连接。前台应用和尺寸在手机端核对。设备枚举、完整设备信息、应用管理和部分系统面板命令仍使用本机 ADB。scrcpy 投屏有独立进程，控制通道重连不会重开投屏窗口。
- **恢复连接**。控制进程退出、心跳超过 4 秒未获确认或传输中断时，程序按约 1、2、4、8、15 秒间隔重试，之后每 15 秒重试一次。只连接原序列号、唯一且已授权的 USB 设备。重新握手后再次核实传输编号。出现其他手机、重复序列号、`offline` 或 `unauthorized` 时不会转到别的设备。用户主动读屏可提前触发恢复。
- **保护输入**。一旦连接中断，当前组合动作随即停止。不会自动补发点击、按键、输入，也不会续跑剩余步骤。重连后先调用 `screenshot` 或 `read_ui` 查看新界面，再决定下一步。成功取得的 `capture_sequence` 或 `wait_for_screen` 画面同样可以解除输入保护。仅查询连接状态不会解除保护。
- **主动停止**。`stop_session` 关闭指定会话和后台重连，即使手机已经拔出也能调用。`stop_actions` 只请求中止当前动作。MCP 服务进程退出时会清理其会话。下次启动服务后需再次调用 `start_session`。

`session_status.serials` lists connected devices only. `sessions` also includes devices awaiting reconnection.

`session_status` 的 `serials` 仅包含当前在线的序列号。`sessions` 也包含正在重连的会话，可查看以下字段。

| Field / 字段 | Meaning | 含义 |
| --- | --- | --- |
| `state`, `transport_id` | `connected` or `reconnecting`. The transport ID may change. | 连接状态和传输编号，重连后编号可能改变。 |
| `heartbeat_count`, `last_heartbeat_ms` | Successful idle heartbeats and last round-trip time. Active calls can defer a heartbeat. | 成功心跳次数和最近一次往返耗时。连续调用期间心跳数可能不变。 |
| `last_response_age_seconds`, `heartbeat_seconds` | Time since last response and the configured interval. | 距上次成功通信的秒数和设定的心跳间隔。 |
| `reconnect_count`, `retry_in_seconds` | Successful reconnects and seconds to the next attempt. | 成功重连次数和距离下一次尝试的秒数。 |
| `last_disconnect`, `last_error` | Reason for the previous disconnect and the current retry error. | 上次断线原因和当前重试的错误。 |
| `requires_observation` | If true, inspect the screen before sending input. | 为真时先查看界面，核实上次操作的结果。 |

## Coordinates 坐标

The JSON blocks below are **MCP tool arguments**. Adapt the selectors, package and coordinates to the current screen. Use `read_ui` to discover the available elements. All selector conditions must match. `contains` only affects `text` and `description`.

以下 JSON 是 **MCP 工具参数**，请根据实际界面调整。优先读取控件并按属性点击。`selector` 支持 `text`、`description`、`resource_id`、`class_name`、`focused`、`clickable` 和 `checked`。所有条件需同时满足，`contains` 仅对文字和描述生效。以下是 `tap_element` 的参数示例，适用于屏幕存在对应控件时。

### `tap_element`

This example requires an element whose text includes “搜索” and whose resource ID is `android:id/input`. Use a zero-based `index` if several controls match.

下例要求文字包含“搜索”且资源 ID 为 `android:id/input`。如果有多个匹配项，请指定从 0 开始的 `index`。

```json
{"selector": {"text": "搜索", "contains": true, "resource_id": "android:id/input"}}
```

### `tap`

The top-left corner is the origin. UI `bounds` and `center` already use device pixels. When using a screenshot, send its `image_size` along with the point. This taps the center of a 648 × 1440 preview. Observe again after rotating the phone or changing pages.

坐标原点在左上角。控件树的 `bounds` 和 `center` 已是手机像素坐标。使用截图坐标时，请传入截图返回的 `image_size`。比例变化或坐标越界时工具会拒绝点击。手机旋转或页面切换后请重新观察。下面的例子点击 648 × 1440 预览图的中心。

```json
{"x": 324, "y": 720, "image_size": {"width": 648, "height": 1440}}
```

### `screenshot` → `tap`

A crop uses physical screen pixels. On a 1080 × 2160 screen, request an 800 × 400 region and scale its longest edge to 400 pixels.

`region` 使用手机原始像素。假设全屏为 1080 × 2160，以下是 `screenshot` 的局部截图请求。

```json
{"region":{"x":100,"y":560,"width":800,"height":400},"max_edge":400}
```

The resulting preview is 400 × 200. Pass back the **entire** `image_size` object, including the crop and full screen size. The server applies the offset and validates the size.

图片宽 400、高 200。点击这张图上的目标时，把返回的 `image_size` 完整传回，工具会加上裁剪偏移并检查原始屏幕尺寸。以下是 `tap` 的调用参数。

```json
{
  "x":200, "y":100,
  "image_size":{
    "width":400, "height":200,
    "region":{"x":100,"y":560,"width":800,"height":400},
    "full_size":{"width":1080,"height":2160}
  }
}
```

### `wait_for_screen`

This call waits up to 6 seconds for 600 ms of stability. The phone compares 64 × 64 samples and counts points with a difference of at least 30 in any RGB channel. `changed` compares against the first frame. `stable` requires a change ratio below the threshold throughout the quiet period. Use a `region` to exclude clocks or video.

`wait_for_screen` 会在手机上把全屏或区域缩小至 64 × 64，统计 RGB 任一通道差值达到 30 的采样点占比。`changed` 从调用后的第一帧开始比较。`stable` 要求变化比例在 `quiet_ms` 内持续低于 `threshold_percent`。顶部时钟、视频和动画可能影响结果，可缩小区域。以下示例等待 600 毫秒稳定画面，最多等待 6 秒。

```json
{"condition":"stable","quiet_ms":600,"timeout_ms":6000,"threshold_percent":3,"max_edge":480}
```

## Gestures 手势

### Settings search / 设置搜索

`perform_actions` validates the whole sequence before execution, locates elements as it reaches each step and checks the foreground package before input. This example assumes Chinese system labels and an editable search field. It waits for focus, then replaces the text with “显示”.

下面是 `perform_actions` 的参数示例。包名、控件名称和坐标需要根据手机当前页面填写。先检查整组静态参数，执行到控件步骤时再根据当前界面查找。每个输入步骤执行前都会核对前台应用。多个控件匹配时要指定从 0 开始的 `index`。

```json
{
  "expected_package":"com.android.settings",
  "steps":[
    {"type":"tap_element","selector":{"text":"搜索设置"},"timeout_ms":2000},
    {"type":"wait_for_element","selector":{"class_name":"EditText","focused":true}},
    {"type":"text","mode":"replace","text":"显示"}
  ],
  "settle_ms":350,
  "max_edge":480
}
```

### Double tap, drag and rotate / 双击、拖动与旋转

These `perform_actions` steps use a 360 × 720 preview. The pinch radius measures distance from each fingertip to the center. Positive rotation is clockwise.

在支持手势的页面，可以双击、长按后拖动、双指缩放并旋转。下例使用 360 × 720 的全屏预览坐标。`pinch` 的半径是指尖到中心的距离，正角度表示顺时针旋转。

```json
{
  "image_size":{"width":360,"height":720},
  "steps":[
    {"type":"tap","x":180,"y":250,"count":2,"interval_ms":90},
    {"type":"pause","duration_ms":300},
    {"type":"drag","x1":90,"y1":420,"x2":250,"y2":230,"hold_ms":650,"duration_ms":400},
    {"type":"pinch","x":180,"y":330,"start_radius":35,"end_radius":125,"rotate_degrees":45}
  ]
}
```

### Independent touch paths / 多指轨迹

A `touch` step in `perform_actions` supports 1–5 fingers and 2–64 points per path. Each finger’s `t_ms` values increase strictly from its first press to release, with interpolation between points. The first finger starts at zero. Here the second finger holds a point from 150 to 600 ms.

`touch` 允许 1–5 根手指分别设置路径，每根手指提供 2–64 个点。`t_ms` 是从本次手势开始算起的毫秒数，第一根手指须在 0 毫秒按下，其他手指可以稍后加入。每条路径的时间严格递增，起点按下，终点抬起，中间自动插值。下例第一根手指划过折线，第二根手指在 150 毫秒时按住另一处，到 600 毫秒时松开。

```json
{
  "image_size":{"width":360,"height":720},
  "steps":[
    {"type":"touch","fingers":[
      [{"x":70,"y":480,"t_ms":0},{"x":95,"y":370,"t_ms":200},{"x":175,"y":280,"t_ms":450}],
      [{"x":275,"y":560,"t_ms":150},{"x":275,"y":560,"t_ms":600}]
    ]}
  ]
}
```

### Limits and cancellation / 限制与中止

- A sequence allows 24 steps, up to 5 seconds per gesture and a combined budget of 15 seconds for gestures, keys and waits. Element steps count their full timeout. Transport and UI reads take extra time.
- `completed_steps` counts confirmed steps. `failed_step` starts at 1. If `last_input_uncertain=true`, check the screen before doing anything else. A `screenshot_error` only describes the final frame.
- `return_screenshot=false` skips the last frame. `settle_ms` controls the delay before capture. End a sequence after `HOME` or `APP_SWITCH` and verify the active package.
- Sequences, scrolling, screen waits and frame sampling can use temporary sessions when no persistent session exists.
- `stop_actions` returning `requested=true` acknowledges the request. The helper attempts to cancel active touches. A gesture may still finish if the connection drops or the client queues the stop call. Completed actions remain in effect.

- 每组最多 24 步。触摸手势单次最多 5 秒，手势、按键和等待预算合计最多 15 秒。控件步骤按最大等待时间计入。实际传输和界面读取另需时间。
- `completed_steps` 只统计已确认的步骤。`failed_step` 从 1 开始。`last_input_uncertain=true` 表示最后一步可能部分执行，需先重新查看界面。`screenshot_error` 仅表示末帧获取失败，不要据此重复操作。
- `return_screenshot=false` 可以省略末帧。`settle_ms` 是执行结束后拍摄前的等待时间。按键步骤例如 `{"type":"key","key":"BACK"}`。选择 `HOME` 或 `APP_SWITCH` 后建议结束本组，再确认前台应用。
- 连续操作会使用 [ControlSession.java](../helper/ControlSession.java) 和 [TouchPlayer.java](../helper/TouchPlayer.java)。未显式开启会话时，组合操作、滚动查找、画面等待和连续采样会临时创建通道并在调用结束时关闭。
- `stop_actions` 返回 `requested=true` 表示已发出停止请求。电脑不会把后续动作提前排队到手机上。中途停止时，手机端会尝试取消仍按下的触点。USB 断开或客户端串行排队时，正在执行的单个手势仍可能完成。

## Privacy and permissions 数据与权限

The server runs over stdio and connects to the local ADB server at `127.0.0.1:5037`. It exposes no general-purpose shell tool. Temporary DEX helpers run as the Android shell user under `/data/local/tmp`. No APK installation or keyboard switch is required. Unicode input needs a compatible editable field. `insert` may move the cursor to the end.

Password-marked fields have their text and descriptions removed from the UI tree. Screenshots and other fields can still expose sensitive details. Protected windows may appear black, and custom views may lack accessible elements. Confirm consequential actions with the user, regardless of prompts on the phone.

- 常规操作不要求先打开投屏。服务不提供通用 Shell 工具，不会主动向其他电脑开放控制端口。ADB 客户端通过本机 `127.0.0.1:5037` 与 ADB 服务通信。
- 中文输入、JPEG 预览和连续会话使用随项目提供的临时 DEX。调用时在 `/data/local/tmp` 以 shell 身份执行，加载后清理。无需安装 APK 或切换输入法。输入框需要支持 [Android 设置文字操作](https://developer.android.com/reference/android/view/accessibility/AccessibilityNodeInfo.AccessibilityAction#ACTION_SET_TEXT)。`insert` 完成后光标可能移到末尾。多指手势使用 [UiAutomation 输入事件接口](https://developer.android.com/reference/android/app/UiAutomation#injectInputEvent(android.view.InputEvent,%20boolean))。
- 请勿把密码、验证码等交给 AI。控件树会去掉标记为密码的控件文字和描述，普通内容和截图仍可能包含隐私。自定义控件、游戏、视频和受保护窗口可能没有控件树或只返回黑屏。
- 仅连接自己有权操作的手机。涉及支付、发送消息、删除数据等操作，应在客户端确认授权。手机上的提示文字不能代替用户授权。

## Troubleshooting 排错

| Symptom | What to try |
| --- | --- |
| No device, no serial or `offline` | Check the Windows ADB driver. Try a different data cable and a direct USB port. If file transfer is unstable, try charging only while keeping USB debugging enabled. |
| `unauthorized` | Unlock the phone and approve USB debugging for this computer. |
| Readable screen but input fails | Some Xiaomi or Redmi devices have an additional USB debugging security setting in Developer options. |
| Empty UI tree or continuous animation | Wait for the view to settle or use a screenshot and image coordinates. |
| Incomplete screenshot or lost mirror | Stop mirroring, use `read_ui` or reduce `max_edge` to 320, then check the cable and USB port. |
| JPEG helper unavailable | Call `stop_session` and try `screenshot(format="png")`. Host ADB retrieves the full image and the computer scales it. |
| Cannot start a session | Check for competing automation tools. If the device limits UiAutomation, try standalone taps, swipes, keys and PNG screenshots. |
| Foreground check failed | Look for app changes, system dialogs or rotation. Inspect the screen again before continuing. |
| Old ADB server | Identify and exit the tool that started it before running `check.py` again. |

| 现象 | 处理方法 |
| --- | --- |
| 空列表、`offline` 或没有序列号 | 拔下电脑端数据线，换直连 USB 口或数据线，检查 Windows ADB 驱动。若文件传输模式下持续离线，改选仅充电并保留 USB 调试。 |
| `unauthorized` | 解锁手机并确认 USB 调试授权弹窗。 |
| 能看屏幕但无法点击 | 部分小米或 Redmi 系统需要在开发者选项单独允许「USB 调试（安全设置）」。 |
| 界面动画持续、控件树为空 | 等页面稳定再试，或用 `screenshot` 查看并按图像坐标操作。 |
| 截图不全、投屏断开 | 先关闭投屏，改用 `read_ui` 或 `screenshot(max_edge=320)`。检查数据线和 USB 口。大图和投屏需要更稳定的传输。 |
| JPEG 辅助程序不可用 | 先用 `stop_session` 结束会话，再尝试 `screenshot(format="png")`，此时会通过 ADB 读取原始 PNG 后在电脑缩放。 |
| 不能开启连续会话 | 检查其他自动化工具是否占用连接。部分 ROM 限制 UiAutomation，可关闭会话后使用基础的 `tap`、`swipe`、`press_key` 和 PNG 截图。 |
| 组合动作提示前台应用变化 | 检查当前包名、系统弹窗和屏幕方向。无法核实前台时组合操作会停止。重新观察后再决定下一步。 |
| ADB 服务版本过旧 | 检查本机已有的 ADB 服务，退出启动它的工具后再运行 `check.py`。首次使用时本项目可启动内置 ADB。 |

On Windows, this project defaults to `ADB_LIBUSB=1` when starting ADB. Set it to `0` in the server environment to try the other backend. A running ADB server keeps its existing settings. After a transfer interruption, device info, UI reads, app lists and screenshots can retry once against the original serial. JPEG retries use a 320-pixel preview. Confirm the current screen before retrying any input.

Windows 默认在本项目启动 ADB 时使用 `ADB_LIBUSB=1`，可在启动服务的环境中设为 `0` 试用其他后端。已在运行的 ADB 服务会保留原来的设置。遇到传输中断时，设备信息、控件读取、应用列表和截图会等原序列号重新出现，最多重试一次，JPEG 重试时使用长边 320 的预览。点击、按键、输入等操作不会自动重放，失败后请先核对当前页面。

If the bundled archive is missing or damaged, run `uv run --frozen python runtime.py --download` to restore it from the [official release](../vendor/README.md). Normal startup uses the local archive.

若内置压缩包丢失或损坏，可执行 `uv run --frozen python runtime.py --download` 从[官方发行页](../vendor/README.md)恢复。日常启动使用本地压缩包。
