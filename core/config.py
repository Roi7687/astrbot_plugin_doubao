"""豆包搜索插件配置与异常定义（修改后需重载插件生效）。"""

import os

# 插件根目录（core/ 的上级目录）
PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.path.join(PLUGIN_DIR, "auth_state.json")       # 登录后的 storage_state（可选）
QR_FILE = os.path.join(PLUGIN_DIR, "qrcode.png")                # /db登录 的二维码临时截图
CONVERSATIONS_FILE = os.path.join(PLUGIN_DIR, "conversations.json")
TMP_DIR = os.path.join(PLUGIN_DIR, "doubao_tmp")

# ── 浏览器 ────────────────────────────────────────────────────────────────
BROWSER_LOCALE = "zh-CN"
BROWSER_TIMEZONE = "Asia/Shanghai"
# 默认无头；排查网页时可用环境变量 DOUBAO_HEADLESS=0 临时显示浏览器窗口
HEADLESS = os.environ.get("DOUBAO_HEADLESS", "1").strip().lower() not in ("0", "false", "no", "off")

# ── 会话行为 ──────────────────────────────────────────────────────────────
IDLE_TIMEOUT_SECONDS = 300          # 会话无活动后静默移除本地会话记录（秒）
MAX_IMAGE_BYTES = 8 * 1024 * 1024   # 单张图片超过该大小会尝试压缩

# 自动触发：@机器人（或私聊）直接提问，无需 /db 指令。
# ⚠️ 与原「AI搜索 / aisearch」插件同时安装并同时开启自动触发会产生双回复；
# 二选一启用，或把其中一个的 AUTO_TRIGGER 设为 False。
AUTO_TRIGGER = True

# ── 豆包网页版 ────────────────────────────────────────────────────────────
DOUBAO_ORIGIN = "https://www.doubao.com"
DOUBAO_BASE = DOUBAO_ORIGIN + "/chat/"
DEFAULT_IMAGE_PROMPT = "请详细描述这张图片的内容。"
DEFAULT_QUOTE_PROMPT = "请针对我引用的这条消息进行回答。"
CARD_COVER_HINT = "（随附卡片封面图，请侧重描述封面画面，并结合卡片摘要作答）"

# 回答流等待上限（秒）。豆包深度思考/长回答可能较慢，默认给足 5 分钟。
REPLY_TIMEOUT_SECONDS = 300
# 发出问题后多久没看到任何 /chat/completion 请求，就按页面提示判断是否被登录/风控拦截。
COMPLETION_APPEAR_TIMEOUT_SECONDS = 25


class AuthError(Exception):
    """需要登录或登录凭证失效。"""


class ConversationError(Exception):
    """豆包页面异常、发送失败、风控或业务流错误。"""


class ImagePrepareError(ConversationError):
    """图片下载/解析失败（当前消息图片与引用图片都不可用时抛出）。"""


class DoubaoStreamError(ConversationError):
    """豆包 /chat/completion SSE 返回了 STREAM_ERROR。"""

    def __init__(self, code, message: str, extra: dict | None = None):
        self.code = code
        self.error_message = message
        self.extra = extra or {}
        super().__init__(message)
