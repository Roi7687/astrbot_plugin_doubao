"""豆包扫码登录：独立无头浏览器 → 截取登录弹窗二维码 → 保存 storage_state。

2026-12 实测登录弹窗结构：
- 首页右上角按钮文本「登录」；
- 弹窗标题「登录以解锁更多功能 / 使用豆包或飞书账号登录」；
- 右侧二维码容器是 ``div[class*="qrcode"]``（内部是 SVG + 豆包图标），
  可直接对该容器截图，发给聊天用户后用豆包/飞书 App 扫码。
登录成功没有固定的跳转 URL，本模块以「弹窗消失 + 右上角不再有登录按钮」
且稳定 3 秒为判据，然后把 cookies/localStorage 保存到 auth_state.json。
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading

from cloakbrowser import launch_async

from .config import (
    BROWSER_LOCALE,
    BROWSER_TIMEZONE,
    DOUBAO_BASE,
    HEADLESS,
    QR_FILE,
    STATE_FILE,
)

logger = logging.getLogger("astrbot")


class LoginTaskState:
    """登录线程与 async 之间共享的信号容器（字段与 main 约定一致）。"""

    def __init__(self):
        self.qr_path: str | None = None
        self.qr_ready = threading.Event()
        self.success = False
        self.done = threading.Event()
        self.error: object = None


def _close_popup_js() -> str:
    return """() => {
        const vis = el => { const s=getComputedStyle(el), r=el.getBoundingClientRect(); return s.display!=='none' && s.visibility!=='hidden' && r.width>1 && r.height>1; };
        const closers = [...document.querySelectorAll("button[aria-label='关闭']")].filter(vis);
        if (closers.length) { closers[0].click(); return true; }
        return false;
    }"""


LOGIN_STATE_JS = r"""() => {
    const vis = el => { const s=getComputedStyle(el), r=el.getBoundingClientRect(); return s.display!=='none' && s.visibility!=='hidden' && r.width>1 && r.height>1; };
    const text = (document.body.innerText || '');
    const loginBtn = [...document.querySelectorAll('button')].some(e => vis(e) && (e.innerText || '').trim() === '登录');
    const modal = text.includes('登录以解锁更多功能') || (text.includes('手机号登录') && text.includes('抖音一键登录'));
    const qr = [...document.querySelectorAll("[class*='qrcode']")].some(vis);
    return {url: location.href, loginBtn, modal, qr, text: text.slice(0, 1200)};
}"""


class DoubaoAuthenticator:
    """在独立线程中执行扫码登录（不占用主会话的 asyncio.Lock）。"""

    def execute_login_flow(self, task_state):
        asyncio.run(self._async_login(task_state))

    async def _async_login(self, task_state):
        browser = None
        try:
            logger.info("🚀 [DB-Login] 正在启动独立登录浏览器...")
            browser = await launch_async(
                headless=HEADLESS,
                humanize=True,
                locale=BROWSER_LOCALE,
                timezone=BROWSER_TIMEZONE,
            )
            context = await browser.new_context(
                locale=BROWSER_LOCALE,
                timezone_id=BROWSER_TIMEZONE,
                viewport={"width": 1280, "height": 900},
            )
            page = await context.new_page()
            page.set_default_timeout(30000)
            await page.goto(DOUBAO_BASE, wait_until="domcontentloaded", timeout=60000)
            await page.locator("div[contenteditable='true']").first.wait_for(
                state="visible", timeout=30000
            )
            # 等首屏推广弹窗可能出现，先把它关掉（否则会挡住「登录」按钮）
            await asyncio.sleep(4.5)
            for _ in range(3):
                if not await page.evaluate(_close_popup_js()):
                    break
                await asyncio.sleep(0.8)

            clicked = await page.evaluate(
                """() => {
                    const vis = el => { const s=getComputedStyle(el), r=el.getBoundingClientRect(); return s.display!=='none' && s.visibility!=='hidden' && r.width>1 && r.height>1; };
                    const b = [...document.querySelectorAll('button,[role=button]')].find(e => vis(e) && (e.innerText||'').trim() === '登录');
                    if (!b) return false;
                    b.click();
                    return true;
                }"""
            )
            if not clicked:
                # 可能已有有效登录态（例如环境复用了状态，但这里通常是干净上下文）
                state = await page.evaluate(LOGIN_STATE_JS)
                if not state.get("loginBtn"):
                    logger.info("✅ [DB-Login] 页面没有「登录」按钮，疑似已是登录态，直接保存凭证。")
                    await context.storage_state(path=STATE_FILE)
                    task_state.success = True
                    return
                raise RuntimeError("未找到豆包首页的「登录」按钮。")

            qr = page.locator("[class*='qrcode']").first
            try:
                await qr.wait_for(state="visible", timeout=20000)
            except Exception as e:
                raise RuntimeError(f"未找到登录二维码容器（网页可能改版）: {e}") from e
            # 等二维码 SVG 渲染稳定
            await asyncio.sleep(1.2)
            await qr.screenshot(path=QR_FILE, animations="disabled")
            if not QR_FILE or not os.path.exists(QR_FILE):
                raise RuntimeError("二维码截图失败。")
            logger.info("📸 [DB-Login] 已截取豆包登录二维码，等待扫码...")
            task_state.qr_path = QR_FILE
            task_state.qr_ready.set()

            # 等待扫码。判据：登录弹窗消失 且 右上角「登录」按钮消失，稳定 3 秒。
            wait_seconds = int(getattr(task_state, "wait_seconds", 180))
            deadline = asyncio.get_event_loop().time() + wait_seconds
            quiet_since = None
            last_state = {}
            while asyncio.get_event_loop().time() < deadline:
                try:
                    last_state = await page.evaluate(LOGIN_STATE_JS)
                except Exception:
                    last_state = {}
                logged_in_like = bool(
                    last_state
                    and not last_state.get("modal")
                    and not last_state.get("loginBtn")
                    and not last_state.get("qr")
                )
                if logged_in_like:
                    quiet_since = quiet_since or asyncio.get_event_loop().time()
                    if asyncio.get_event_loop().time() - quiet_since >= 3.0:
                        break
                else:
                    quiet_since = None
                await asyncio.sleep(1.5)
            else:
                raise RuntimeError(
                    f"扫码未完成或二维码已过期（{wait_seconds} 秒内没有检测到登录成功）。请重新发送 /db登录。"
                )

            logger.info(f"✅ [DB-Login] 检测到登录成功: {last_state.get('url', '')[:90]}")
            # 给 SPA 一点时间写完 localStorage 与轮换 cookies
            await asyncio.sleep(2.0)
            await context.storage_state(path=STATE_FILE)
            logger.info(f"💾 [DB-Login] 登录凭证已保存: {STATE_FILE}")
            task_state.success = True
        except Exception as e:
            logger.error(f"❌ [DB-Login] 登录流程异常: {e}")
            task_state.error = e
        finally:
            if browser:
                try:
                    await browser.close()
                except Exception:
                    pass
            task_state.done.set()
