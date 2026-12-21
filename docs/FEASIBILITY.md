# 未登录访问豆包聊天页：实测记录

> 测试环境：Windows、`cloakbrowser==0.3.30`（Chromium 146.0.7680.177）、全新无痕上下文（不加载任何 cookies / localStorage / auth_state）
> 目标：`https://www.doubao.com/chat/`

## 结论

**在本次测试网络环境中，未登录无法从豆包拿到回复；但不能据此断言其他网络环境下也绝对不行。**

页面加载、输入框和发送按钮都正常；发送提问也被网页接受并真正发出了 `/chat/completion` 请求，
但响应是 HTTP 200 的 SSE，首帧业务错误为：

```text
event: STREAM_ERROR
data: {"error_code":710022002,"error_msg":"当前服务访问频繁，请稍后重试","extra":{"ack":"1"}}
event: SSE_REPLY_END
data: {"end_type":3}
```

同时页面顶部弹出 toast「当前服务访问频繁，请稍后重试」，随后页面跳到
`https://www.doubao.com/chat/?from_logout=1` 重新载入，没有任何回答正文。
我们用 `humanize=False` / `humanize=True`、多个全新浏览器上下文以及实际插件的 `DoubaoSessionCore` 共验证多次，结果一致。

![未登录发送后页面提示“当前服务访问频繁，请稍后重试”](images/anonymous_risk_toast.png)

## 观察到的完整链路

1. `GET https://www.doubao.com/chat/` → 200，中文首页渲染完成，`div.tiptap.ProseMirror[contenteditable="true"]` 输入框可见；
   默认会有一个「下载电脑版」活动弹窗，点 `button[aria-label="关闭"]` 可关掉。
2. 点输入框并用 `keyboard.insert_text` 写入文字，输入区出现 `button[aria-label="发送"]`；按 Enter 后输入框清空，
   URL 变为 `https://www.doubao.com/chat/local_<数字>`，说明网页确实受理了输入。
3. 浏览器发出 `POST https://www.doubao.com/chat/completion?...`（HTTP 200，`text/event-stream`）。
4. 流内容为 `SSE_HEARTBEAT → STREAM_ERROR(710022002) → SSE_REPLY_END`；随后另一个自动重放流返回
   `710020702 system error`，同样没有正文。
5. 页面弹 toast 并把会话切回首页 `/chat/?from_logout=1`；本地会话页 `local_<数字>` 没有可读取的回答。

> 公开项目 `dsh-connect-doubao` 的协议研究把 `710022004` 归为风控/限流类错误。
> 本次 `710022002` 的错误文案明确是「当前服务访问频繁，请稍后重试」，说明匿名模式很可能受**网络环境 / 访问频率**影响，
> 换一个干净网络可能有机会，但本插件不能依赖它稳定工作。

## 登录弹窗里有没有“免登录直接使用”？

没有找到。点击右上角「登录」后，弹窗只有：

- 手机号登录
- 飞书一键登录
- 抖音一键登录
- 打开 豆包/飞书 App 扫码登录

页面 HTML 与弹窗文本中也没有「不登录」「免登录」「游客」「直接使用」等入口；
首页本身则把输入框直接显示出来，所以我们在实现中**先走匿名上下文尝试**，遇到风控/登录提示时再引导扫码登录。

![豆包登录弹窗](images/login_modal.png)

## 其他实测

- **图片上传本身可以在未登录状态完成**：点击输入区左下角的纯图标「+」按钮后，页面动态生成
  `input[data-testid="upload-file-input"]`（`multiple`，accept 含 `.png .jpeg .jpg .webp` 以及 PDF/Office/音频扩展名）。
  选择一张 PNG 后很快完成了 `prepare_upload → TOS 上传 → CommitImageUpload`，出现 blob 缩略图与「解释图片」建议。
  随后用实际的 `send_image_message` 走完整链路（上传图片 → 输入问题 → 发送）也收到同一个 `710022002` 风控错误，所以图片问答也未能在匿名下拿到回答。
- `GET /im/chain/recent_conv` 返回的 `conv_extra` 里会出现 `can_chat: "true"`，但实际发送仍被 `710022002` 拦住，
  因此不能把「能发请求」误判成「能拿到回复」。
- 开发期间的探针脚本已整理为 `tests/manual_*.py`（会真实联网/打开浏览器，不纳入离线单测）。

## 已登录态验证

1. 人工扫码确认后登录成功，`storage_state` 写入 `auth_state.json`；凭证内容不记录、不输出。
2. 新进程用该文件加载上下文后访问 `/chat/`：首页没有「登录」按钮，进入已登录状态。
3. 已登录态文本提问可正常返回答案；同一会话两轮追问能保持上下文；`new_conversation()` 得到不同的 `session_id`，`switch_conversation()` 切回旧会话后仍保留上下文。
4. 调试时发现登录态首页加载存在短暂的过渡 textarea（可能在点击前被 Tiptap 输入框替换，cloakbrowser humanize 点击报 `Element not found while scrolling into view`）。
   已在 `core/session_core.py` 的 `_locate_composer` 加 0.3 秒稳定复核、`_type_and_send` 加 `_focus_composer`（点击/DOM focus 重试 3 次）修复；修复后连续多轮、换会话测试均通过。

结论：**扫码登录 → 保存 storage_state → 新进程复用 → 真实豆包回复 → 多轮/多会话切换全部打通。** 匿名态仍受 `710022002` 风控限制；登录态未再出现该错误。

## 对插件设计的影响

1. 不强制要求 `auth_state.json`；没有凭证时用干净的匿名上下文启动，先尝试免登录；扫码后同一套代码直接加载 `storage_state`，无需改代码。
2. 通过 Playwright 监听 `/chat/completion` 的 response 并解析 SSE，显式识别 `STREAM_ERROR` 业务码，
   给出「当前服务访问频繁，请稍后重试 + 可发送 /db登录 扫码登录」这类可操作提示，而不是干等 300 秒超时。
3. 增加可选 `/db登录`（或 `/db login`）：独立无头浏览器打开登录弹窗，截取 `[class*="qrcode"]` 二维码发到聊天，
   扫码成功后保存 `storage_state` 到 `auth_state.json`；下次启动自动加载登录态。
4. 登录成功后 `storage_state` 由 `context.storage_state()` 保存；新进程用同一文件加载后已实测能正常问答。
   若以后豆包再改版，优先看 `core/session_core.py` 的 `_locate_composer` / `_focus_composer` / `_read_ui_gate`。
