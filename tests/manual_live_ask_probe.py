"""真实浏览器端到端探针：用实际 DoubaoSessionCore 问一句。

默认只在临时 conversations.json 中记录，不污染插件状态。
有 auth_state.json 时自动使用登录态；没有则走匿名上下文。
加 ``--image`` 参数时改为上传一张本地图片并提问（验证完整图片链路）。
"""
import asyncio
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import core.session_core as sc
from core.config import AuthError, ConversationError

TMP = tempfile.mkdtemp(prefix="doubao_live_core_")
sc.CONVERSATIONS_FILE = os.path.join(TMP, "conversations.json")


async def main():
    core = sc.DoubaoSessionCore()
    started = time.time()
    try:
        if "--image" in sys.argv:
            img = os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                "docs", "images", "login_modal.png",
            )
            created, answer = await core.send_image_message("请描述这张图片。", [img])
        else:
            created, answer = await core.send_message("1+1等于几？请只回答数字。")
        print("SUCCESS", created, "elapsed", round(time.time() - started, 1))
        print("ANSWER_START")
        print(answer[:4000])
        print("ANSWER_END")
    except AuthError as e:
        print("AUTH_REQUIRED", round(time.time() - started, 1), type(e).__name__, str(e)[:1000])
    except ConversationError as e:
        print("CONVERSATION_ERROR", round(time.time() - started, 1), type(e).__name__, str(e)[:1600])
    except Exception as e:
        print("UNEXPECTED", round(time.time() - started, 1), type(e).__name__, repr(e))
    finally:
        print("CONVERSATIONS", core.conversations)
        print("CURRENT_URL", getattr(core.page, "url", None) if core.page else None)
        await core.close()
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
