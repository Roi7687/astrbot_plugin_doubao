# astrbot_plugin_doubao（豆包搜索）

> 参考 [astrbot_plugin_aisearch](https://github.com/Roi7687/astrbot_plugin_aisearch) 的架构重写的豆包网页版问答插件。
> 通过 `cloakbrowser` 驱动 [豆包聊天页](https://www.doubao.com/chat/)，不调用 API；支持多会话、图文/引用消息与可选扫码登录。

## 🔬 先回答：不登录能拿到回复吗？

**在本次测试环境中不能。** 详情与证据见 [docs/FEASIBILITY.md](docs/FEASIBILITY.md)。

- 页面能正常打开，能输入、能发送；浏览器确实发出了 `POST /chat/completion`（HTTP 200，`text/event-stream`）。
- 但 SSE 第一帧业务错误是 `710022002`「当前服务访问频繁，请稍后重试」，页面随后弹同样 toast 并跳回 `/chat/?from_logout=1`，没有回答正文。
- 登录弹窗只有手机号 / 飞书 / 抖音 / 扫码登录，**没有「不登录直接使用」入口**。
- `humanize=False/True`、全新上下文、插件实际 `DoubaoSessionCore` 共验证多次，结果一致。这更像网络环境 / 匿名频控问题，无法证明所有网络都不行，但插件不能依赖匿名模式稳定工作。

因此本插件的行为是：**不强制登录，先用干净匿名上下文尝试；若服务端风控/要求登录，给出明确提示并引导 `/db登录` 扫码**。

**已登录态已实测**：人工扫码登录成功并保存 `storage_state`；新进程加载该凭证后首页为已登录状态。已登录态的文本问答、同会话多轮上下文、新建会话与切回旧会话均验证通过，SSE 成功流解析和登录持久化正常。

![匿名发送后豆包提示当前服务访问频繁](docs/images/anonymous_risk_toast.png)

## ✨ 功能

- **先匿名、后登录**：无需预先配置凭证；`/db登录` 才需要扫码（打开独立无头浏览器，把登录弹窗二维码截图发到聊天）。
- **@ 即问**：群聊 @机器人 或私聊发文字/图片/引用消息自动向豆包提问；也可用 `/db <问题>`。
- **图文同会话**：文字与图片在同一当前会话中上传；只发图不写字时用默认图片提示词。
- **引用/卡片/合并转发**：沿用参考插件的纯函数解析——引用文本与图片一起进 prompt，QQ 小程序/音乐卡片压成简洁描述并可上传封面，合并转发整理成「谁说了什么」清单。
- **多会话 + 本地 id**：`/db new`、`/db list`、`/db switch <id>`；`conversations.json` 持久化，空闲 300 秒后静默删除豆包服务端会话并移除本地记录；重启/重载后会为恢复的会话补上清理计时器。
- **SSE 级回复解析**：直接读取浏览器实际的 `/chat/completion` 流，处理 `STREAM_MSG_NOTIFY` + `STREAM_CHUNK`/`CHUNK_DELTA`、累计式分块去重、排除私密思考块，以 `SSE_REPLY_END` 判断完整结束；把 `710022002` / `710022004` / `710020702` 转为可操作提示。
- **图片格式适配**：豆包 accept 图片扩展名只有 `.png/.jpg/.jpeg/.webp`；gif/bmp 等自动经 Pillow 重编码为 PNG，`.img` 等按魔数补正确扩展名。
- **防刷屏/防误触**：自动忽略机器人自身消息、其他指令消息；图片上传失败、页面改版等都有清楚的中文错误提示。
- **QQ 官方键盘按钮**：复用参考插件的按钮逻辑，其他平台自动回退纯文本。
- **卸载清理**：`terminate()` 取消空闲计时器并关闭浏览器，避免重载插件留下旧浏览器进程。

## 📦 安装

1. 把整个 `astrbot_plugin_doubao/` 目录放到 AstrBot 的 `data/plugins/` 下（本次已放在该实例的 `core/data/plugins/`）。
2. 安装依赖（如果 AstrBot 还没装过）：

   ```powershell
   python -m pip install -r requirements.txt
   ```

   依赖：`cloakbrowser==0.3.30`、`playwright==1.60.0`、`httpx`、`Pillow`（与参考插件同一套浏览器自动化栈）。当前实例的 venv 已全部具备。
3. 重载插件或重启 AstrBot。

> **与原 AI搜索插件冲突提醒**：两个插件都注册了 `event_message_type(ALL)` 自动触发。如果同时启用且都 `AUTO_TRIGGER=True`，@机器人 消息可能被先加载的插件独占（通常原插件先响应），或者出现双回复。
> 建议二选一启用；想共存时，把其中一个插件的 `core/config.py` 中 `AUTO_TRIGGER` 设为 `False`。`/db` 指令本身不会与原插件的 `/ais`、`/搜索` 冲突。本次没有修改原插件。

## 🚀 使用

### 提问方式

| 场景 | 操作 |
|---|---|
| 群聊文字提问 | `@机器人 今天有什么大新闻` |
| 私聊提问 | 直接发送文字 |
| 指令提问 | `/db 今天有什么大新闻`（别名 `/豆包`） |
| 仅图片提问 | `@机器人` + 图片（可附文字） |
| 引用提问 | 引用一条消息 + `@机器人 回答一下这个问题` |
| 卡片/聊天记录 | 直接发送或引用卡片 / 合并转发消息再提问 |

只要文字/图片/引用里至少有一项；群聊未 @ 机器人时不会拦截。仅图片无文字用 `DEFAULT_IMAGE_PROMPT`，仅引用无正文用 `DEFAULT_QUOTE_PROMPT`。

### 指令 `/db`（别名：`豆包`）

| 指令 | 说明 |
|---|---|
| `/db <问题>` | 在当前会话提问（无会话自动创建） |
| `/db new`（`reset`/`重置`/`新会话`） | 开启新会话，旧会话保留 |
| `/db list`（`列表`/`状态`/`session`） | 查看会话列表（👉 为当前） |
| `/db switch <id>`（`切换`） | 按本地 id 切换，如 `/db switch 2` |
| `/db help`（`帮助`） | 查看帮助 |
| `/db login`（`login`/`登录`） | 触发扫码登录，等价于 `/db登录`（`/豆包登录`） |

> 提示：`filter.command("db", alias={"豆包"})` 让 `/豆包 ...` 也可以；`/db登录` 是单独注册的指令，所以既可以发 `/db登录`，也可以发 `/db login`。

### 首次/重新登录

1. 发送 `/db登录`（或 `/db login`），未登录时会发来一张二维码截图；二维码约 14 秒生成，3 分钟内有效。
2. 用 **豆包 App 或飞书 App** 扫码并在手机上确认。
3. 成功后凭证保存到插件目录 `auth_state.json`（含 cookies/localStorage，**切勿提交或公开**），浏览器内核自动重置；再发问题即可。

说明：
- 首次访问页面会弹「下载电脑版」活动弹窗，插件会自动关掉，不需要手动点。
- 二维码过期/超时后重新发送 `/db登录` 即可。
- 登录凭证过期或换账号后，重新扫码会覆盖 `auth_state.json`。
- 当前版本没有接入手机号/飞书 OAuth 的自动值守，只实现扫码。

## ⚙️ 配置（`core/config.py`，改后重载）

| 配置 | 默认 | 说明 |
|---|---|---|
| `AUTO_TRIGGER` | `True` | 是否自动响应 @/私聊（与原 AI搜索插件同时启用时注意二选一） |
| `IDLE_TIMEOUT_SECONDS` | `300` | 会话空闲后静默删除豆包服务端会话并移除本地记录 |
| `MAX_IMAGE_BYTES` | `8MB` | 单图超限时尝试压缩（Pillow 1024px / JPEG q70） |
| `REPLY_TIMEOUT_SECONDS` | `300` | 等待回复流结束上限 |
| `COMPLETION_APPEAR_TIMEOUT_SECONDS` | `25` | 发出后多久没看到 `/chat/completion` 就判断被登录/风控/改版拦截 |
| `HEADLESS` / 环境变量 `DOUBAO_HEADLESS=0` | `True` | 需要肉眼看浏览器排查时可设为 `0`/`false` |

## 🧩 代码结构

```text
astrbot_plugin_doubao/
├── main.py                       # AstrBot 插件入口 /db、/db登录、自动触发、引用+图片链路
├── core/
│   ├── config.py                 # 路径、超时、AUTO_TRIGGER、异常定义
│   ├── command_parser.py         # /db 子命令解析（纯函数）
│   ├── session_core.py           # DoubaoSessionCore：多会话 + 浏览器 + SSE 捕获 + 图片上传
│   ├── sse_protocol.py           # 豆包 SSE 解析（BLOCK、CHUNK、错误码映射，纯函数）
│   ├── login_core.py             # 独立登录线程、二维码截图、storage_state 保存
│   ├── doubao_images.py          # 豆包图片白名单 / 重编码（纯函数）
│   ├── quote_parser.py           # 引用/卡片/合并转发解析（沿用参考插件，纯函数）
│   └── file_utils.py             # 图片魔数识别（沿用参考插件，纯函数）
├── tests/
│   ├── test_command_parser.py    # /db 指令解析 32 项
│   ├── test_sse_protocol.py      # SSE 解析 10 组（含真实 710022002 文案/思考块隔离）
│   ├── test_session_core_mock.py # 多会话/持久化/空闲清理/URL 解析（mock 浏览器）
│   ├── test_wait_logic.py        # 等回复：错误优先级、自动重放重试成功、不完整流、登录/风控快速失败
│   ├── test_quote_flow.py        # 真实 AstrBot 消息链驱动 on_message /doubao_command（20 组断言）
│   ├── test_doubao_images.py     # 豆包图片规范化
│   ├── test_quote_parser.py      # 引用/卡片/合并转发（沿用）
│   ├── test_file_utils.py        # 文件魔数/扩展名（沿用）
│   └── manual_*.py               # 需真实联网/浏览器的开发探针（默认不运行）
├── docs/FEASIBILITY.md           # 未登录可行性实测报告
├── docs/images/                  # 实测截图
├── metadata.yaml
├── requirements.txt
├── LICENSE                       # AGPL-3.0（与原插件一致）
└── README.md
```

关键设计：

- **为什么用 SSE 而不是 DOM 取答案**：豆包助手消息的 class 名随前端构建变化，匿名报错时甚至没有回答节点；而浏览器 `/chat/completion` 的 SSE 有固定的 `event:`、业务错误码和 `SSE_REPLY_END`，成功时可直接拼出完整 Markdown 文本。即使网页 CSS 改版，取答复这条主链路也更稳。
- **`SSE_REPLY_END` 才算完成**：只看到一部分文字就断流的流视为不完整，直接报错不返回半截；`STREAM_ERROR` 优先展示 `710022002`/`710022004` 这类有信息量的业务错误，`710020702` 这类重放 system error 放在后面。
- **登录状态可选**：没有 `auth_state.json` 不报错、不阻拦；存在时作为 Playwright `storage_state` 加载。`/db登录` 完成后关闭主浏览器内核，让新凭证在下次请求生效。
- **空闲清理会删除服务端会话**：到期后通过豆包侧栏「更多 → 删除 → 确认」完成真实删除，页面会发出自己的签名请求 `/im/conversation/batch_del_user_conv`；若页面改版或网络失败则记录 warning 并仍移除本地记录。
- **自动关闭延迟推广弹窗**：登录态首页会延迟出现「下载电脑版」模态，遮挡输入框会导致点击/Enter 报 `pointer_events check: element is covered by <IMG>`；现在每次聚焦、发送前都会识别并关闭这类非登录弹窗，发送用 `page.keyboard.press` 避免被遮挡元素的点击检查卡住。

## 🧪 测试

在插件目录用 AstrBot 的 Python 运行（无需联网的测试）：

```powershell
python tests/test_command_parser.py
python tests/test_sse_protocol.py
python tests/test_doubao_images.py
python tests/test_session_core_mock.py
python tests/test_wait_logic.py
python tests/test_quote_parser.py
python tests/test_file_utils.py
python tests/test_quote_flow.py   # 需要 AstrBot 运行时；自动向上定位 instances/<id>/core
```

需要真实联网的手工探针（会访问豆包、可能触发风控，不要高频反复运行）：

```powershell
python tests/manual_live_ask_probe.py    # 用当前凭证（没有则匿名）问一句
python tests/manual_live_ask_probe.py --image   # 图片上传 → 提问完整链路
python tests/manual_login_live.py        # 生成登录二维码并等待人工扫码，成功后写 auth_state.json
python tests/manual_logged_in_flow.py    # 已登录：两轮上下文（需已有 auth_state.json）
python tests/manual_logged_in_sessions.py # 已登录：新建/切换会话上下文（需已有 auth_state.json）
python tests/manual_upload_probe.py      # 验证点击“+”并上传图片缩略图（不发送）
python tests/manual_login_qr_probe.py    # 验证二维码截图链路（短超时后自动退出，不扫码）
```

本次结果：8 个离线测试全部通过（含 AstrBot 消息链端到端 `test_quote_flow.py`）；匿名态通过实际 `DoubaoSessionCore` 走完发送并正确抛出 `710022002` 提示，图片上传→提问链路同样被同一风控拦截；二维码截图链路正常；**人工扫码后已登录态文本问答、两轮上下文、新建会话并切回旧会话全部通过**。

已用 AstrBot 运行时成功 `import` 并实例化 `DoubaoSearchPlugin`，但当前 AstrBot 服务/QQ 平台未运行，所以没有在聊天窗口里实际收发 `/db` 消息。

## ⚠️ 已知限制

- 豆包网页和风控规则随时可能变化；如选择器失效，优先改 `core/session_core.py` 顶部 `COMPOSER_SELECTORS`、`_ensure_file_input`、`_click_plus_button`。
- 未登录的可用性高度依赖网络环境与访问频率，匿名模式可能被风控 (`710022002`)；建议扫码登录后使用。
- 已登录态已验证文本问答、多轮上下文、新会话与切换；已登录态的图片问答、深度思考/联网搜索等网页端模式未单独覆盖。若前端更改流事件格式，日志 `[DB] /chat/completion ...` 会打印 `events=...`，据此更新 `core/sse_protocol.py`。
- 豆包上传支持更多文档（PDF/Office/音频等），本插件图片链路只规范化图片；其它文件类型未接入，会在 `doubao_images.ensure_doubao_image` 报错并跳过。
- 会话切换依赖保存的 `conv.url` 能重新载入；若豆包清理了该会话或改版，插件会提示并重建会话。

## 📄 许可证

沿用参考插件的 AGPL-3.0，见 [LICENSE](LICENSE)。
