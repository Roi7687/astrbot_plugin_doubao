"""用实际 DoubaoSessionCore._upload_images 验证图片注入与预览（不发送提问）。"""
import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.session_core import DoubaoSessionCore

IMG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "images", "login_modal.png")


async def main():
    core = DoubaoSessionCore()
    try:
        await core._init_browser()
        await core._open_new_chat()
        t = time.time()
        await core._upload_images([IMG])
        print("UPLOAD_OK elapsed", round(time.time() - t, 1))
        info = await core.page.evaluate(
            """() => ({blobs: [...document.querySelectorAll('img')].filter(e => (e.src||'').startsWith('blob:')).length, text: (document.body.innerText||'').slice(-700)})"""
        )
        print("BLOBS", info["blobs"])
        print("TEXT_TAIL", info["text"].replace("\n", " | ")[-500:])
    except Exception as e:
        print("PROBE_ERROR", type(e).__name__, str(e)[:1200])
    finally:
        await core.close()


if __name__ == "__main__":
    asyncio.run(main())
