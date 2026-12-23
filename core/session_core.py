"""豆包（doubao.com/chat）网页端会话核心。

与参考插件（astrbot_plugin_aisearch 的 DeepSeekSessionCore）相同的产品语义：
常驻一个反检测无头浏览器、本地多会话 + 递增 id、空闲静默清理、串行化页面操作。
区别是网页端换成了豆包，并且**不强制登录**：
- 有 auth_state.json 就用它（登录后的 storage_state）；
- 没有就以干净的匿名上下文访问，先尝试免登录提问；
- 豆包返回风控/要求登录时，把原始业务错误转成可操作提示，引导 /db登录。

文本回复优先从浏览器实际的 /chat/completion 响应流中解析（见 sse_protocol.py），
避免依赖豆包改版频繁的助手消息 CSS；图片上传使用输入区“+”菜单里的
input[data-testid="upload-file-input"]（2026-12 实测）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import asdict, dataclass
from urllib.parse import urlsplit

from cloakbrowser import launch_async
from .config import (
    BROWSER_LOCALE,
    BROWSER_TIMEZONE,
    COMPLETION_APPEAR_TIMEOUT_SECONDS,
    CONVERSATIONS_FILE,
    DEFAULT_IMAGE_PROMPT,
    DOUBAO_BASE,
    DOUBAO_ORIGIN,
    HEADLESS,
    IDLE_TIMEOUT_SECONDS,
    REPLY_TIMEOUT_SECONDS,
    STATE_FILE,
    AuthError,
    ConversationError,
    DoubaoStreamError,
)
from .doubao_images import ensure_doubao_image
from .sse_protocol import (
    CompletionResult,
    describe_stream_error,
    parse_completion_stream,
)

logger = logging.getLogger("astrbot")

# 豆包输入框（2026-12 实测：Tiptap/ProseMirror 的 contenteditable 富文本）
COMPOSER_SELECTORS: tuple[str, ...] = (
    "div.tiptap.ProseMirror[contenteditable='true']",
    "div.ProseMirror[contenteditable='true']",
    "div[contenteditable='true']",
    "div[contenteditable='']",
    "[role='textbox'][contenteditable='true']",
    "[role='textbox']",
    "textarea",
)

# 页面「需要登录」特征（登录弹窗 / 登录页）
LOGIN_UI_MARKERS: tuple[str, ...] = (
    "登录以解锁更多功能",
    "手机号登录",
    "抖音一键登录",
    "飞书一键登录",
    "打开 豆包/飞书 App 扫码登录",
)

# 豆包风控/频控在页面上显示的提示（如 710022002 的 toast）
UI_RISK_MARKERS: tuple[str, ...] = (
    "当前服务访问频繁",
    "访问过于频繁",
    "请求过于频繁",
    "操作过于频繁",
)

# 短暂等待：一次聊天可能会连续收到多个 /chat/completion（网页自动重放/重试）。
# 第一个流以错误结束后，等一小段时间确认是否还有重试流。
RESPONSE_QUIET_SECONDS = 2.5


@dataclass
class Conversation:
    """单个豆包会话的本地元数据。"""

    local_id: int = 0
    session_id: str = ""
    url: str = ""
    message_count: int = 0
    created_at: float = 0.0
    last_active: float = 0.0
    destroyed: bool = False  # 历史兼容（当前实现销毁即删除记录）

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Conversation":
        allowed = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in allowed})


@dataclass
class _StreamCapture:
    result: CompletionResult | None = None
    read_error: str = ""
    http_status: int = 0
    url: str = ""


def extract_chat_id(url: str) -> str:
    """从豆包聊天 URL 中取会话段（/chat/local_xxx 或 /chat/<id>）。"""
    try:
        path = urlsplit(url or "").path.rstrip("/")
    except Exception:
        path = ""
    m = re.search(r"/chat/([^/]+)$", path)
    if not m:
        return ""
    value = m.group(1).strip()
    if value in ("", "chat"):
        return ""
    return value


class DoubaoSessionCore:
    """豆包网页端会话核心（全异步、单页面串行、多会话持久化）。"""

    def __init__(self):
        self.browser = None
        self.context = None
        self.page = None
        self.lock = asyncio.Lock()
        self.conversations: dict[int, Conversation] = {}
        self.next_id = 1
        self.current_id: int | None = None
        self._closing = False
        self._last_success_result: CompletionResult | None = None
        self._load_conversations()

    # ───────────────────────── 对外 API ─────────────────────────

    @property
    def current_conversation(self) -> Conversation | None:
        if self.current_id is None:
            return None
        return self.conversations.get(self.current_id)

    async def send_message(self, text: str) -> tuple[bool, str]:
        """在当前会话发送文本（无会话自动创建）。返回 (是否新建, 回答文本)。"""
        async with self.lock:
            self._check_closing()
            conv, created = await self.ensure_current_locked()
            result = await self._send_query(text)
            self._mark_active(conv)
            return created, result

    async def send_image_message(self, text: str, image_paths: list) -> tuple[bool, str]:
        """在当前会话上传图片并提问。返回 (是否新建, 回答文本)。"""
        async with self.lock:
            self._check_closing()
            conv, created = await self.ensure_current_locked()
            await self._upload_images(image_paths)
            result = await self._send_query(text or DEFAULT_IMAGE_PROMPT)
            self._mark_active(conv)
            return created, result

    async def switch_conversation(self, local_id: int) -> tuple[Conversation, bool]:
        """按本地 id 切换会话，返回 (会话, 是否因页面失效而重建)。"""
        async with self.lock:
            self._check_closing()
            conv = self.conversations.get(local_id)
            if not conv:
                raise ConversationError(
                    f"找不到会话 #{local_id}，请先发送 /db list 查看可用会话。"
                )
            try:
                await self._goto_session(conv)
            except ConversationError as e:
                logger.warning(
                    f"⚠️ [DB] 会话 #{local_id} 页面已失效（{e}），自动重建..."
                )
                new_conv = await self._create_conversation()
                new_conv.local_id = conv.local_id
                new_conv.created_at = conv.created_at
                self.conversations[local_id] = new_conv
                self.current_id = local_id
                self._save_conversations()
                return new_conv, True
            self.current_id = local_id
            self._save_conversations()
            return conv, False

    async def new_conversation(self) -> Conversation:
        """打开一个全新的豆包对话并设为当前；旧会话记录保留。"""
        async with self.lock:
            self._check_closing()
            conv = await self._create_conversation()
            self._register(conv)
            return conv

    async def destroy_conversation(self, local_id: int) -> bool:
        """空闲超时后删除豆包服务器端会话，并移除本地会话记录。

        锁内二次校验真实空闲时间；若等待锁期间有新活动则放弃销毁。
        服务端删除为 best effort（走豆包网页的侧栏「更多 → 删除」）；
        即使页面改版/网络失败也会移除本地记录，避免过期会话继续占用 id。
        全部会话销毁后 id 计数归 1。返回是否真的移除了记录。
        """
        async with self.lock:
            conv = self.conversations.get(local_id)
            if not conv or conv.destroyed:
                return False
            # 容忍计时器刚睡满 300 秒时几毫秒的调度误差（与 main._idle_waiter 的 -1 秒一致）
            if time.time() - conv.last_active < IDLE_TIMEOUT_SECONDS - 1:
                return False
            await self._delete_session_best_effort(conv)
            del self.conversations[local_id]
            if self.current_id == local_id:
                self.current_id = None
            if not self.conversations:
                self.next_id = 1
            self._save_conversations()
            logger.info(
                f"⏳ [DB] 会话 #{local_id} 空闲超时，已删除并移除记录。"
            )
            return True

    def get_conversation(self, local_id: int) -> Conversation | None:
        return self.conversations.get(local_id)

    def conversation_summary(self, local_id: int) -> dict:
        conv = self.conversations.get(local_id)
        now = time.time()
        if not conv:
            return {"local_id": local_id, "exists": False}
        remain = 0 if conv.destroyed else max(
            0, int(IDLE_TIMEOUT_SECONDS - (now - conv.last_active))
        )
        return {
            "local_id": local_id,
            "exists": True,
            "destroyed": conv.destroyed,
            "session_id": conv.session_id or "本地草稿",
            "message_count": conv.message_count,
            "created_at": time.strftime("%m-%d %H:%M", time.localtime(conv.created_at)),
            "last_active": time.strftime("%m-%d %H:%M", time.localtime(conv.last_active)),
            "idle_remain": remain,
            "is_current": local_id == self.current_id,
        }

    def list_summary(self) -> list[dict]:
        return [self.conversation_summary(i) for i in sorted(self.conversations)]

    def is_browser_alive(self) -> bool:
        if self.browser is None:
            return False
        try:
            return bool(self.browser.is_connected())
        except Exception:
            return True

    async def close(self):
        """安全关闭浏览器（插件卸载/重载、登录成功后重置内核时调用）。"""
        async with self.lock:
            self._closing = True
            try:
                if self.browser:
                    try:
                        await self.browser.close()
                    except Exception as e:
                        logger.warning(f"⚠️ [DB] 关闭浏览器异常: {e}")
                    self.browser = None
                    self.context = None
                    self.page = None
                logger.info("🔴 [DB] 浏览器已关闭。")
            finally:
                self._closing = False

    # ───────────────────────── 元数据与状态 ─────────────────────────

    def _check_closing(self):
        if self._closing:
            raise ConversationError("会话正在关闭中，请稍后重试")

    def _register(self, conv: Conversation):
        if not self.conversations:
            self.next_id = 1
        conv.local_id = self.next_id
        self.next_id += 1
        self.conversations[conv.local_id] = conv
        self.current_id = conv.local_id
        self._save_conversations()
        logger.info(f"🟢 [DB] 已创建会话 #{conv.local_id}。")

    def _load_conversations(self):
        try:
            if not os.path.exists(CONVERSATIONS_FILE):
                return
            with open(CONVERSATIONS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or "conversations" not in data:
                return
            self.next_id = int(data.get("next_id") or 1)
            self.current_id = data.get("current_id")
            for _k, d in (data.get("conversations") or {}).items():
                if not isinstance(d, dict):
                    continue
                conv = Conversation.from_dict(d)
                if conv.local_id:
                    self.conversations[conv.local_id] = conv
            stale = [i for i, c in self.conversations.items() if c.destroyed]
            for i in stale:
                del self.conversations[i]
            changed = bool(stale)
            if not self.conversations and self.next_id != 1:
                self.next_id = 1
                changed = True
            if self.current_id not in self.conversations:
                self.current_id = None
            # 保证 next_id 大于任何已有 id，避免旧数据/手工编辑造成 id 冲突
            if self.conversations:
                max_id = max(self.conversations)
                if self.next_id <= max_id:
                    self.next_id = max_id + 1
                    changed = True
            if changed:
                self._save_conversations()
            logger.info(
                f"📂 [DB] 已加载会话元数据: {len(self.conversations)} 个（下一个 id={self.next_id}）"
            )
        except Exception as e:
            logger.warning(f"⚠️ [DB] 加载会话元数据失败: {e}")

    def _save_conversations(self):
        try:
            with open(CONVERSATIONS_FILE, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "next_id": self.next_id,
                        "current_id": self.current_id,
                        "conversations": {
                            str(k): c.to_dict() for k, c in self.conversations.items()
                        },
                    },
                    f,
                    ensure_ascii=False,
                    indent=2,
                )
        except Exception as e:
            logger.warning(f"⚠️ [DB] 保存会话元数据失败: {e}")

    def _mark_active(self, conv: Conversation):
        conv.message_count += 1
        conv.last_active = time.time()
        self.current_id = conv.local_id
        try:
            url = self.page.url if self.page else ""
            sid = extract_chat_id(url)
            if sid and "/chat/" in url and "from_logout=1" not in url:
                conv.url = url
                conv.session_id = sid
            elif self._last_success_result and self._last_success_result.conversation_id:
                # SSE_ACK 给了真实 conversation_id，而页面 URL 还没来得及更新
                sid = self._last_success_result.conversation_id
                conv.session_id = sid
                conv.url = DOUBAO_ORIGIN + "/chat/" + sid
        except Exception:
            pass
        self._save_conversations()

    async def ensure_current_locked(self) -> tuple[Conversation, bool]:
        """（持锁调用）确保当前会话的页面已打开。返回 (会话, 是否新建)。"""
        conv = self.current_conversation
        if conv and not conv.destroyed:
            try:
                await self._goto_session(conv)
                return conv, False
            except ConversationError as e:
                logger.warning(
                    f"⚠️ [DB] 会话 #{conv.local_id} 页面已失效（{e}），移除记录并新建..."
                )
                self.conversations.pop(conv.local_id, None)
                if self.current_id == conv.local_id:
                    self.current_id = None
                if not self.conversations:
                    self.next_id = 1
                self._save_conversations()
        conv = await self._create_conversation()
        self._register(conv)
        return conv, True

    # ───────────────────────── 浏览器生命周期 ─────────────────────────

    async def _init_browser(self):
        """按需启动浏览器；没有登录凭证时仍然启动（匿名尝试）。"""
        if self.browser:
            return
        logger.info("🚀 [DB] 正在启动豆包无头浏览器内核...")
        try:
            self.browser = await launch_async(
                headless=HEADLESS,
                humanize=True,
                locale=BROWSER_LOCALE,
                timezone=BROWSER_TIMEZONE,
            )
            kwargs = {
                "locale": BROWSER_LOCALE,
                "timezone_id": BROWSER_TIMEZONE,
            }
            if os.path.exists(STATE_FILE):
                try:
                    self.context = await self.browser.new_context(
                        storage_state=STATE_FILE, **kwargs
                    )
                    logger.info("🔑 [DB] 已加载 auth_state.json（登录态）。")
                except Exception as e:
                    logger.warning(
                        f"⚠️ [DB] auth_state.json 无法加载（{e}），以干净匿名上下文启动。"
                    )
                    self.context = await self.browser.new_context(**kwargs)
            else:
                self.context = await self.browser.new_context(**kwargs)
                logger.info("🟡 [DB] 未找到 auth_state.json，先以匿名上下文访问豆包。")
            self.page = await self.context.new_page()
            self.page.set_default_timeout(30000)
        except Exception as e:
            # 启动失败时把半成品清理掉，下一次仍可重试
            try:
                if self.browser:
                    await self.browser.close()
            except Exception:
                pass
            self.browser = None
            self.context = None
            self.page = None
            raise ConversationError(f"启动浏览器失败：{e}") from e

    async def _create_conversation(self) -> Conversation:
        await self._open_new_chat()
        conv = Conversation(created_at=time.time(), last_active=time.time())
        conv.url = self._canonical_url(self.page.url if self.page else DOUBAO_BASE)
        conv.session_id = extract_chat_id(conv.url)
        return conv

    def _canonical_url(self, url: str) -> str:
        try:
            parts = urlsplit(url)
            path = parts.path.rstrip("/") or "/chat"
            return f"{DOUBAO_ORIGIN}{path}"
        except Exception:
            return DOUBAO_BASE

    async def _open_new_chat(self):
        """打开一个全新的豆包空白对话页并等输入框出现。"""
        await self._init_browser()
        try:
            await self.page.goto(DOUBAO_BASE, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            raise ConversationError(f"打开豆包聊天页失败：{e}") from e
        await asyncio.sleep(0.8)
        await self._dismiss_popups()
        try:
            await self._locate_composer(timeout=30)
        except ConversationError:
            raise
        # 若仍有历史消息留在页面（极少见：URL 回到 /chat 但 SPA 保留旧对话），点「新对话」
        try:
            has_messages = await self.page.evaluate(
                """() => {
                    const ed = document.querySelector('[contenteditable="true"]');
                    return !!(ed && ed.getBoundingClientRect().height > 0 && document.querySelector('[class*="message"], [data-testid*="message"]'));
                }"""
            )
            # 仅记录，不强依赖 message 类名；直接以重新导航到 /chat/ 作为新对话。
            if has_messages:
                logger.debug("[DB] 新对话页存在疑似历史消息节点，仍使用当前空白输入区。")
        except Exception:
            pass

    async def _goto_session(self, conv: Conversation):
        """导航回已记录的豆包会话。失败抛 ConversationError（调用方会重建）。"""
        await self._init_browser()
        if not conv.url or not extract_chat_id(conv.url):
            await self._open_new_chat()
            return
        try:
            await self.page.goto(conv.url, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            raise ConversationError(f"打开会话页面失败：{e}") from e
        await asyncio.sleep(0.6)
        await self._dismiss_popups()
        await self._locate_composer(timeout=25)
        cur_sid = extract_chat_id(self.page.url)
        expected = conv.session_id or extract_chat_id(conv.url)
        if expected and cur_sid != expected:
            snippet = await self._page_snippet(120)
            raise ConversationError(
                f"豆包会话地址已变化（{cur_sid or self.page.url}，页面：{snippet or '无文本'}）"
            )
        await asyncio.sleep(0.3)

    # ───────────────────────── 页面基础工具 ─────────────────────────

    async def _page_snippet(self, limit: int = 160) -> str:
        try:
            text = await self.page.evaluate(
                """(n) => (document.body.innerText || '').replace(/\\s+/g, ' ').slice(0, n)""",
                limit,
            )
            return (text or "").strip()
        except Exception:
            return ""

    async def _dismiss_popups(self):
        """关闭下载电脑版/活动等推广弹窗，不关闭登录弹窗。

        2026-12 起登录态首页会延迟弹出「下载电脑版 · 使用完整功能」的模态
        对话框（带全屏遮罩，里面有一张 444×560 的 IMG）。它可能恰好在点击
        输入框或打字之后才出现，覆盖住输入框，导致后续 humanize 的点击/
        Enter 报 ``pointer_events check: element is covered by <IMG>``。

        这里直接遍历可见的 ``[role=dialog]``：跳过登录弹窗；其它推广弹窗
        点其中的 aria-label=关闭 或「下次提醒我」等关闭按钮。用 DOM click
        而不是 Playwright click，以免动画期间的 pointer-events 检查卡住。
        """
        for _ in range(4):
            try:
                clicked = await self.page.evaluate(
                    """() => {
                        const vis = el => {
                            const s=getComputedStyle(el), r=el.getBoundingClientRect();
                            return s.display!=='none' && s.visibility!=='hidden' && r.width>1 && r.height>1;
                        };
                        const loginMarkers = ['登录以解锁更多功能','手机号登录','抖音一键登录','飞书一键登录','打开 豆包/飞书 App 扫码登录'];
                        const dialogs = [...document.querySelectorAll('[role="dialog"],[aria-modal="true"]')].filter(vis);
                        for (const d of dialogs) {
                            const text = d.innerText || '';
                            if (loginMarkers.some(m => text.includes(m))) continue;
                            const closers = [...d.querySelectorAll('button[aria-label="关闭"],[role="button"][aria-label="关闭"]')].filter(vis);
                            if (closers.length) {
                                closers[closers.length - 1].click();
                                return true;
                            }
                            const alt = [...d.querySelectorAll('button,[role="button"]')].filter(vis).find(e => {
                                const t = (e.innerText || '').trim();
                                return ['下次提醒我','关闭','我知道了','暂不需要'].includes(t);
                            });
                            if (alt) { alt.click(); return true; }
                        }
                        return false;
                    }"""
                )
            except Exception as e:
                logger.debug(f"[DB] 关闭推广弹窗时页面读取失败: {e}")
                break
            if not clicked:
                break
            await asyncio.sleep(0.45)

    async def _locate_composer(self, timeout: float = 20.0):
        """轮询定位一个**稳定可见**的豆包输入框。找不到时附当前页面片段。

        登录态首页加载时可能短暂出现一个临时 textarea，随后被 Tiptap 富文本
        输入框替换；因此找到候选后要再观察约 0.3 秒确认它仍可见、仍在 DOM 中。
        """
        deadline = time.time() + max(float(timeout), 1.0)
        while True:
            found = None
            for selector in COMPOSER_SELECTORS:
                try:
                    loc = self.page.locator(selector)
                    count = await loc.count()
                    if count == 0:
                        continue
                    for i in range(min(count, 5)):
                        candidate = loc.nth(i)
                        if await candidate.is_visible():
                            found = candidate
                            break
                except Exception:
                    continue
                if found is not None:
                    break
            if found is not None:
                try:
                    await asyncio.sleep(0.3)
                    if await found.is_visible() and await found.evaluate(
                        "el => !!el.isConnected"
                    ):
                        return found
                except Exception:
                    pass
            try:
                url = self.page.url or ""
            except Exception:
                url = ""
            if any(k in url for k in ("/login", "passport.", "sso.doubao")):
                raise AuthError("豆包登录页要求重新登录。")
            if time.time() >= deadline:
                snippet = await self._page_snippet(180)
                raise ConversationError(
                    "未找到豆包输入框（网页可能改版、页面未加载完或当前处于登录页）。"
                    f"当前页面：{snippet or '（无文本）'}"
                )
            await asyncio.sleep(0.4)

    async def _looks_logged_out(self) -> bool:
        """通过右上角是否还有「登录」按钮粗略判断是否匿名访问。"""
        try:
            return bool(
                await self.page.evaluate(
                    """() => {
                        const vis = el => { const s=getComputedStyle(el), r=el.getBoundingClientRect(); return s.display!=='none' && s.visibility!=='hidden' && r.width>1 && r.height>1; };
                        return [...document.querySelectorAll('button')].some(e => vis(e) && (e.innerText||'').trim() === '登录');
                    }"""
                )
            )
        except Exception:
            return False

    def _login_hint(self, logged_out: bool) -> str:
        if logged_out:
            return "当前是未登录访问，豆包对匿名请求的风控更严。可发送 /db登录 用豆包/飞书 App 扫码登录后再试。"
        return "若持续失败，可到豆包网页手动完成验证，或发送 /db登录 重新扫码登录。"

    async def _read_ui_gate(self) -> tuple[str, str]:
        """读取页面当前文本；返回 (kind, detail)。

        kind: "" / "login"（登录弹窗） / "risk"（风控 toast）
        """
        try:
            text = await self.page.evaluate("() => (document.body.innerText || '').slice(-5000)")
        except Exception:
            return "", ""
        if any(m in text for m in LOGIN_UI_MARKERS) and (
            "抖音一键登录" in text or "飞书一键登录" in text or "手机号登录" in text
        ):
            return "login", ""
        for marker in UI_RISK_MARKERS:
            if marker in text:
                for line in text.splitlines():
                    if marker in line:
                        return "risk", line.strip()[:200]
                return "risk", marker
        return "", ""

    # ───────────────────────── 输入、发送与等回答 ─────────────────────────

    async def _composer_value(self) -> str:
        try:
            return await self.page.evaluate(
                """() => {
                    const vis = el => { const s=getComputedStyle(el), r=el.getBoundingClientRect(); return s.display!=='none' && s.visibility!=='hidden' && r.width>1 && r.height>1; };
                    const eds = [...document.querySelectorAll('[contenteditable="true"], textarea')].filter(vis);
                    for (const ed of eds) {
                        const v = ('value' in ed ? ed.value : '') || ed.innerText || '';
                        if (v.trim()) return v;
                    }
                    return '';
                }"""
            ) or ""
        except Exception:
            return ""

    async def _wait_composer_cleared(self, timeout: float) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            value = (await self._composer_value()).strip()
            if not value:
                return True
            await asyncio.sleep(0.3)
        return False

    async def _insert_text(self, composer, text: str):
        """一次性原子写入文本（多行不会被 Enter 拆成多条消息）。"""
        used = False
        try:
            await self.page.keyboard.insert_text(text)
            await asyncio.sleep(0.25)
            used = bool((await self._composer_value()).strip())
        except Exception as e:
            logger.debug(f"[DB] insert_text 失败，改用逐字输入兜底: {e}")
        if not used:
            logger.debug("[DB] insert_text 后输入框仍为空，改用逐字输入兜底（换行替换为空格）")
            await composer.press_sequentially(text.replace("\n", " "), delay=20)
            await asyncio.sleep(0.25)
        if not (await self._composer_value()).strip():
            raise ConversationError("无法把提问写入豆包输入框（网页可能改版或输入区被禁用）。")

    async def _click_send_button(self) -> bool:
        try:
            clicked = await self.page.evaluate(
                """() => {
                    const vis = el => { const s=getComputedStyle(el), r=el.getBoundingClientRect(); return s.display!=='none' && s.visibility!=='hidden' && r.width>1 && r.height>1; };
                    const btns = [...document.querySelectorAll('button,[role=button]')].filter(vis)
                        .filter(el => (el.getAttribute('aria-label') || '').trim() === '发送');
                    const b = btns.find(el => !el.disabled && el.getAttribute('aria-disabled') !== 'true');
                    if (b) { b.click(); return true; }
                    return false;
                }"""
            )
            if clicked:
                return True
        except Exception as e:
            logger.debug(f"[DB] 点击豆包发送按钮失败: {e}")
        return False

    async def _focus_composer(self):
        """聚焦输入框；登录后首页的 DOM 有过渡期，元素可能在点击前被替换。

        采用「定位稳定元素 → 点击」和「重新定位 → DOM focus」交替重试，
        避免 cloakbrowser humanize 点击在旧节点上抛 Element not found。
        """
        last_error = None
        for attempt in range(3):
            await self._dismiss_popups()
            try:
                composer = await self._locate_composer(timeout=20 if attempt == 0 else 8)
                try:
                    await composer.click(timeout=6000)
                    return composer
                except Exception as e:
                    last_error = e
                    logger.debug(f"[DB] 输入框点击失败（第 {attempt + 1} 次）：{e}")
                # 可能是打字/点击后面才弹出的推广弹窗挡住了输入框：先清掉再试
                await self._dismiss_popups()
                await asyncio.sleep(0.4)
                composer = await self._locate_composer(timeout=8)
                focused = await composer.evaluate(
                    """(el) => {
                        try { el.focus(); } catch (e) {}
                        return document.activeElement === el || el.contains(document.activeElement);
                    }"""
                )
                if focused:
                    return composer
            except Exception as e:
                last_error = e
                logger.debug(f"[DB] 定位/聚焦输入框失败（第 {attempt + 1} 次）：{e}")
            await asyncio.sleep(0.8)
        raise ConversationError(
            f"无法聚焦豆包输入框（页面可能仍在加载或已改版）：{last_error}"
        )

    async def _type_and_send(self, text: str):
        await self._dismiss_popups()
        composer = await self._focus_composer()
        await asyncio.sleep(0.25)
        await self._insert_text(composer, text)
        await asyncio.sleep(0.3)
        # 推广弹窗可能在输入期间才延迟出现并盖住输入框。发送前再清一次，
        # 然后用 page.keyboard.press（不再用 locator.press —— humanize 的
        # locator.press 会先对输入框做 pointer-events 点击检查，被弹窗遮挡
        # 时直接抛 ElementNotReceivingEventsError）。
        await self._dismiss_popups()
        await self._focus_composer()
        composer = await self._locate_composer(timeout=10)
        try:
            await composer.evaluate("el => el.focus()")
        except Exception:
            await asyncio.sleep(0.4)
            composer = await self._locate_composer(timeout=10)
            await composer.evaluate("el => el.focus()")
        await self.page.keyboard.press("Enter")
        if not await self._wait_composer_cleared(8):
            logger.info("[DB] Enter 后输入框未清空，尝试点击「发送」按钮...")
            await self._dismiss_popups()
            await self._click_send_button()
            if not await self._wait_composer_cleared(8):
                kind, _detail = await self._read_ui_gate()
                if kind == "login":
                    raise AuthError("豆包要求登录后才能发送消息。")
                raise ConversationError("消息未能发送：输入框内容没有清空（可能被网页拦截）。")

    async def _read_completion_response(self, resp) -> _StreamCapture:
        cap = _StreamCapture(http_status=resp.status, url=resp.url)
        try:
            raw = await resp.body()
            text = raw.decode("utf-8", "replace")
            cap.result = parse_completion_stream(text)
            if cap.result.error_code is not None:
                # 先做脱敏日志：只记录业务码，完整正文不落盘
                logger.info(
                    f"⚠️ [DB] /chat/completion STREAM_ERROR code={cap.result.error_code} "
                    f"msg={cap.result.error_message[:100]}"
                )
            else:
                logger.debug(
                    f"[DB] /chat/completion 解析完成: ended={cap.result.ended}, "
                    f"text_len={len(cap.result.text)}, events={cap.result.events}"
                )
        except Exception as e:
            cap.read_error = repr(e)
        return cap

    async def _wait_for_answer(self, captures: list[asyncio.Task], logged_out: bool) -> str:
        """等待本次发送后的 /chat/completion 流给出完整回复。"""
        total_deadline = time.time() + REPLY_TIMEOUT_SECONDS
        appear_deadline = time.time() + COMPLETION_APPEAR_TIMEOUT_SECONDS
        processed: set[int] = set()
        errors: list[CompletionResult] = []
        incomplete: list[CompletionResult] = []
        read_errors: list[str] = []
        no_task_after = 0.0
        last_ui_check = 0.0

        while True:
            now = time.time()
            # 读取已完成的流
            for idx, task in enumerate(list(captures)):
                if idx in processed or not task.done():
                    continue
                processed.add(idx)
                try:
                    cap: _StreamCapture = task.result()
                except asyncio.CancelledError:
                    continue
                except Exception as e:
                    read_errors.append(repr(e))
                    continue
                if cap.read_error:
                    read_errors.append(cap.read_error)
                    continue
                if cap.result is None:
                    continue
                r = cap.result
                if r.error_code is not None:
                    errors.append(r)
                elif r.text and r.ended:
                    self._last_success_result = r
                    return r.text
                elif r.text and not r.ended:
                    incomplete.append(r)
                elif not r.text and r.ended:
                    incomplete.append(r)

            running = any(not t.done() for t in captures)
            if captures and not running:
                if no_task_after == 0.0:
                    no_task_after = now
                elif now - no_task_after >= RESPONSE_QUIET_SECONDS:
                    break
            else:
                no_task_after = 0.0

            if not captures and now >= appear_deadline:
                kind, detail = await self._read_ui_gate()
                if kind == "login":
                    raise AuthError("豆包弹出登录窗口，需要登录后才能继续。")
                if kind == "risk":
                    raise ConversationError(
                        f"豆包提示「{detail}」（未捕获到回复流）。{self._login_hint(logged_out)}"
                    )
                raise ConversationError(
                    "已发送提问，但未捕获到豆包的回复请求（可能被风控、需要登录或网页改版）。"
                    + self._login_hint(logged_out)
                )

            # 定期看页面是否有登录弹窗/风控提示（没有回复流时也检查，便于快速失败）
            if now - last_ui_check >= 1.5:
                last_ui_check = now
                kind, detail = await self._read_ui_gate()
                if kind == "login":
                    raise AuthError("豆包弹出登录窗口，需要登录后才能继续。")
                if kind == "risk" and (errors or not captures):
                    # 只在已有错误流或根本没收到回复流时采信页面 toast；
                    # 成功回答的正文里也可能出现“请求过于频繁”等字样，不能误判。
                    errors.insert(0, CompletionResult(error_code=710022002, error_message=detail))

            if now >= total_deadline:
                if incomplete and incomplete[0].text:
                    raise ConversationError(
                        f"等待豆包回答超时（{REPLY_TIMEOUT_SECONDS} 秒）：回复流未正常结束，已收到部分内容，不返回半截答案。"
                    )
                raise ConversationError(
                    f"等待豆包回答超时（{REPLY_TIMEOUT_SECONDS} 秒），请稍后重试。"
                    + self._login_hint(logged_out)
                )

            if (errors or incomplete or read_errors) and not running and no_task_after:
                await asyncio.sleep(0.1)
            else:
                await asyncio.sleep(0.3)

        # 所有流都已结束但没有成功结果：给出最有信息量的错误
        if errors:
            # 优先展示明确的业务错误（710022002 / 710022004），再考虑系统重试错误
            def _priority(r: CompletionResult):
                return 0 if r.error_code in (710022002, 710022004) else (1 if r.error_code else 2)

            errors.sort(key=_priority)
            r = errors[0]
            detail = describe_stream_error(r)
            raise DoubaoStreamError(
                r.error_code,
                detail + "\n" + self._login_hint(logged_out),
                r.error_extra,
            )
        if incomplete:
            r = incomplete[-1]
            raise ConversationError(
                "豆包回复流提前结束"
                + (f"（已收到 {len(r.text)} 字但不完整）" if r.text else "（没有正文）")
                + "，请稍后重试。"
                + ("\n" + self._login_hint(logged_out) if logged_out else "")
            )
        if read_errors:
            raise ConversationError(
                "读取豆包回复流失败：" + read_errors[-1][:180] + "\n" + self._login_hint(logged_out)
            )
        raise ConversationError("豆包没有返回可用的回复。" + self._login_hint(logged_out))

    async def _send_query(self, text: str) -> str:
        """在当前页面发送提问并等待本次新的回复流结束。"""
        if not self.page:
            raise ConversationError("豆包页面尚未初始化，请重试。")
        self._last_success_result = None
        captures: list[asyncio.Task] = []

        def on_response(resp):
            try:
                if resp.request.method == "POST" and "/chat/completion" in resp.url:
                    captures.append(asyncio.create_task(self._read_completion_response(resp)))
            except Exception:
                pass

        self.page.on("response", on_response)
        logged_out = await self._looks_logged_out()
        if logged_out:
            logger.info("[DB] 当前为未登录（匿名）访问，先尝试免登录获取回复。")
        try:
            await self._type_and_send(text)
            answer = await self._wait_for_answer(captures, logged_out)
        finally:
            try:
                self.page.remove_listener("response", on_response)
            except Exception:
                pass
            for task in captures:
                if not task.done():
                    task.cancel()
            if captures:
                await asyncio.gather(*captures, return_exceptions=True)
        logger.info(f"💬 [DB] 回答完成（{len(answer)} 字）。")
        return answer

    # ───────────────────────── 图片上传 ─────────────────────────

    async def _click_plus_button(self) -> bool:
        """点输入框左下角的“+”附件入口（2026-12 实测为无文本纯图标按钮）。"""
        try:
            clicked = await self.page.evaluate(
                """() => {
                    const vis = el => { const s=getComputedStyle(el), r=el.getBoundingClientRect(); return s.display!=='none' && s.visibility!=='hidden' && r.width>1 && r.height>1; };
                    const ed = [...document.querySelectorAll('[contenteditable="true"]')].find(vis);
                    const baseY = Math.max((ed ? ed.getBoundingClientRect().bottom : 0), window.innerHeight - 180);
                    const cands = [...document.querySelectorAll('button,[role=button]')].filter(vis)
                        .filter(el => {
                            const r=el.getBoundingClientRect();
                            return r.x > 240 && r.x < window.innerWidth * 0.75 && r.y >= baseY - 120
                                && (el.innerText || '').trim() === '' && r.width >= 24 && r.width <= 64;
                        })
                        .sort((a,b) => a.getBoundingClientRect().x - b.getBoundingClientRect().x);
                    if (!cands.length) return false;
                    cands[0].click();
                    return true;
                }"""
            )
            return bool(clicked)
        except Exception as e:
            logger.debug(f"[DB] 点击“+”附件按钮失败: {e}")
            return False

    async def _ensure_file_input(self):
        """拿到附件 input；新版页面需先点“+”才动态插入 input[type=file]。"""
        loc = self.page.locator("input[data-testid='upload-file-input'], input[type='file']")
        if await loc.count() == 0:
            await self._click_plus_button()
            deadline = time.time() + 8
            while time.time() < deadline:
                if await loc.count() > 0:
                    break
                await asyncio.sleep(0.3)
        count = await loc.count()
        if count == 0:
            raise ConversationError("未找到豆包文件上传入口（点击输入区“+”后没有出现文件选择框，网页可能改版）。")
        # 优先带 upload-file-input 且 accept 含图片的那个
        for i in range(count):
            item = loc.nth(i)
            try:
                accept = (await item.get_attribute("accept")) or ""
                if ".png" in accept.lower() or "image" in accept.lower():
                    return item
            except Exception:
                continue
        return loc.first

    async def _wait_upload_ready(self, baseline_blobs: int, target_count: int, timeout: float) -> bool:
        """等缩略图出现且上传进度消失（豆包上传时会显示 0%…100%）。"""
        deadline = time.time() + timeout
        quiet = 0
        while time.time() < deadline:
            try:
                state = await self.page.evaluate(
                    """() => {
                        const vis = el => { const s=getComputedStyle(el), r=el.getBoundingClientRect(); return s.display!=='none' && s.visibility!=='hidden' && r.width>1 && r.height>1; };
                        const blobCount = [...document.querySelectorAll('img')].filter(e => (e.src || '').startsWith('blob:') && vis(e)).length;
                        const pct = [...document.querySelectorAll('span,div,p')].some(e => {
                            if (!vis(e) || e.children.length > 0) return false;
                            return /^\\s*\\d{1,3}%\\s*$/.test((e.innerText || '').trim());
                        });
                        return {blobCount, pct};
                    }"""
                )
            except Exception:
                state = {"blobCount": 0, "pct": True}
            if state["blobCount"] >= target_count and not state["pct"]:
                quiet += 1
                if quiet >= 2:  # 连续两次（约 1 秒）稳定
                    return True
            else:
                quiet = 0
            await asyncio.sleep(0.5)
        return False

    async def _detect_upload_error(self) -> str:
        try:
            text = await self.page.evaluate("() => document.body.innerText || ''")
        except Exception:
            return ""
        for marker in ("上传失败", "不支持的文件格式", "暂未支持的文件格式", "文件过大", "上传出错"):
            if marker in text:
                for line in text.splitlines():
                    if marker in line:
                        return line.strip()[:200]
                return marker
        return ""

    async def _upload_images(self, image_paths: list):
        existing: list[str] = []
        for p in image_paths:
            if not p or not os.path.exists(p):
                continue
            try:
                fixed = ensure_doubao_image(p)
            except Exception as e:
                logger.warning(f"⚠️ [DB] 图片不可用，跳过: {os.path.basename(p)}（{e}）")
                continue
            if os.path.abspath(fixed) != os.path.abspath(p):
                logger.info(
                    f"🔧 [DB] 图片格式规范化: {os.path.basename(p)} → {os.path.basename(fixed)}"
                )
            existing.append(fixed)
        if not existing:
            raise ConversationError("没有可用的图片文件（可能已过期、下载失败或格式不受支持）。")

        await self._dismiss_popups()
        await self._locate_composer(timeout=20)
        file_input = await self._ensure_file_input()
        try:
            baseline_blobs = await self.page.evaluate(
                "() => [...document.querySelectorAll('img')].filter(e => (e.src || '').startsWith('blob:')).length"
            )
        except Exception:
            baseline_blobs = 0
        target = int(baseline_blobs) + len(existing)
        try:
            await file_input.set_input_files(existing)
        except Exception as e:
            raise ConversationError(f"注入图片到豆包上传框失败：{e}") from e
        logger.info(f"📤 [DB] 已选择 {len(existing)} 张图片，等待豆包上传完成...")
        ok = await self._wait_upload_ready(int(baseline_blobs), target, timeout=90)
        if not ok:
            err = await self._detect_upload_error()
            raise ConversationError(
                err or "图片上传未完成或缩略图未出现（可能格式不受支持或网络较慢），请稍后重试。"
            )
        logger.info("✅ [DB] 图片已上传，开始输入问题...")

    # ───────────────────────── 服务端会话删除 ─────────────────────────

    async def _delete_session_best_effort(self, conv: Conversation) -> bool:
        """通过豆包侧栏 UI 删除服务器端会话（best effort）。

        2026-12 实测：豆包侧栏会话条目为
        ``[data-testid="conversation-list-v2-item"][data-conversation-id="<id>"]``。
        悬停后点 ``chat_list_item_more_button``（更多）→ 菜单「删除」→
        确认框「确定删除对话？」里的「删除」。网页随后会发
        ``POST /im/conversation/batch_del_user_conv``，请求体
        ``cmd: 4171`` 且 ``conversation_id: ["<id>"]``。

        该接口的 query 带 a_bogus 等浏览器侧签名，直接用 httpx 拼请求容易
        失效；因此按用户真实操作路径点 UI，让页面自己签名并发请求。
        删除失败只记录 warning，不影响本地清理。
        """
        sid = conv.session_id or extract_chat_id(conv.url)
        if not sid:
            return False
        try:
            # 插件刚重启/重载时空闲计时器可能立刻触发，此时浏览器尚未初始化；
            # 为真正删除服务端会话，需要按需启动浏览器（有登录态会自动加载）。
            if not self.is_browser_alive() or not self.page:
                await self._init_browser()
            if not self.page:
                return False
            logger.info(f"🗑 [DB] 正在删除豆包服务器端会话 {sid} ...")
            await self.page.goto(DOUBAO_BASE, wait_until="domcontentloaded", timeout=60000)
            # 登录态首页会延迟弹出「下载电脑版」模态；等它出现后清掉，避免遮挡侧栏操作。
            for _ in range(8):
                await self._dismiss_popups()
                await asyncio.sleep(0.7)
            item = self.page.locator(
                f'[data-testid="conversation-list-v2-item"][data-conversation-id="{sid}"]'
            )
            # 等侧栏会话列表加载
            deadline = time.time() + 15
            count = 0
            while time.time() < deadline:
                try:
                    count = await item.count()
                except Exception:
                    count = 0
                if count:
                    break
                await asyncio.sleep(0.5)
            if not count:
                logger.warning(
                    f"⚠️ [DB] 豆包侧栏未找到会话 {sid}，跳过服务端删除（可能不在最近列表或已不存在）。"
                )
                return False

            for attempt in range(2):
                await self._dismiss_popups()
                try:
                    await item.first.scroll_into_view_if_needed(timeout=4000)
                    await item.first.hover(timeout=5000)
                    await asyncio.sleep(0.25)
                    more = item.first.locator('[data-testid="chat_list_item_more_button"]')
                    await more.first.click(timeout=5000)
                    await asyncio.sleep(0.5)
                except Exception as e:
                    logger.debug(f"[DB] 打开会话操作菜单失败（第 {attempt + 1} 次）: {e}")
                    await asyncio.sleep(0.7)
                    continue

                clicked = await self.page.evaluate(
                    """() => {
                        const vis = el => { const s=getComputedStyle(el), r=el.getBoundingClientRect(); return s.display!=='none' && s.visibility!=='hidden' && r.width>1 && r.height>1; };
                        const menus = [...document.querySelectorAll('[role="menu"]')].filter(vis);
                        for (const menu of menus) {
                            const leaves = [...menu.querySelectorAll('*')].filter(e => e.children.length === 0 && (e.innerText || '').trim() === '删除');
                            if (leaves.length) { leaves[0].click(); return true; }
                        }
                        return false;
                    }"""
                )
                if not clicked:
                    logger.debug(f"[DB] 会话菜单里未找到「删除」项（第 {attempt + 1} 次）。")
                    await asyncio.sleep(0.7)
                    continue
                await asyncio.sleep(0.6)
                confirmed = await self.page.evaluate(
                    """() => {
                        const vis = el => { const s=getComputedStyle(el), r=el.getBoundingClientRect(); return s.display!=='none' && s.visibility!=='hidden' && r.width>1 && r.height>1; };
                        const dialogs = [...document.querySelectorAll('[role="dialog"],[aria-modal="true"]')].filter(vis);
                        for (const d of dialogs) {
                            if (!(d.innerText || '').includes('删除')) continue;
                            const buttons = [...d.querySelectorAll('button,[role="button"]')].filter(vis);
                            const b = buttons.find(e => ['删除', '确认删除', '确定删除'].includes((e.innerText || '').trim()));
                            if (b) { b.click(); return true; }
                        }
                        return false;
                    }"""
                )
                if not confirmed:
                    logger.debug(f"[DB] 未找到删除确认按钮（第 {attempt + 1} 次）。")
                    await asyncio.sleep(0.7)
                    # 尝试关掉可能残留的菜单/确认框后再重试
                    await self.page.keyboard.press("Escape")
                    await asyncio.sleep(0.5)
                    continue
                # 等服务端响应并让侧栏移除条目
                for _ in range(12):
                    await asyncio.sleep(0.25)
                    try:
                        if await item.count() == 0:
                            logger.info(f"🗑 [DB] 已删除服务器端会话 {sid}。")
                            return True
                    except Exception:
                        pass
                await asyncio.sleep(0.5)

            logger.warning(f"⚠️ [DB] 服务器端会话 {sid} 删除未确认成功（仍会移除本地记录）。")
            return False
        except Exception as e:
            logger.warning(f"⚠️ [DB] 删除服务器端会话 {sid} 失败（仍会移除本地记录）: {e}")
            return False

    # ───────────────────────── 登录态文件 ─────────────────────────

    @staticmethod
    def has_login_state() -> bool:
        return os.path.exists(STATE_FILE)
