"""已登录态真实会话管理测试：新建 #2 → 再切回 #1 → 验证上下文连续性。"""
import asyncio
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import core.session_core as sc
from core.config import STATE_FILE

TMP = tempfile.mkdtemp(prefix="doubao_logged_in_sessions_")
sc.CONVERSATIONS_FILE = os.path.join(TMP, "conversations.json")


async def main():
    if not os.path.exists(STATE_FILE):
        print("NO_AUTH_STATE: 先运行 manual_login_live.py 并扫码。")
        return
    core = sc.DoubaoSessionCore()
    try:
        t = time.time()
        created1, a1 = await core.send_message("记住数字 17。请只回复：好的。")
        c1 = core.current_conversation
        print("S1_TURN1", round(time.time() - t, 1), created1, repr(a1[:120]), c1.local_id, c1.session_id)

        t = time.time()
        c2 = await core.new_conversation()
        print("NEW_CONV", round(time.time() - t, 1), c2.local_id, repr(c2.session_id), core.current_id)

        t = time.time()
        created2, a2 = await core.send_message("请只回复：新会话。")
        c2 = core.current_conversation
        print("S2_TURN1", round(time.time() - t, 1), created2, repr(a2[:120]), c2.local_id, repr(c2.session_id))
        print("DISTINCT_SESSIONS", bool(c1 and c2 and c1.session_id and c2.session_id and c1.session_id != c2.session_id))

        t = time.time()
        got, rebuilt = await core.switch_conversation(1)
        print("SWITCH_BACK", round(time.time() - t, 1), "id=", got.local_id, "rebuilt=", rebuilt, "url=", core.page.url)

        t = time.time()
        created3, a3 = await core.send_message("我刚才让你记住的数字是多少？请只回复数字。")
        c1b = core.current_conversation
        print("S1_TURN2_AFTER_SWITCH", round(time.time() - t, 1), created3, repr(a3[:300]), c1b.local_id, c1b.session_id, "count=", c1b.message_count)
        print("LIST", [(x["local_id"], x["message_count"], x["is_current"], x["session_id"]) for x in core.list_summary()])
        # new_conversation() 已把 #2 设为当前，所以它第一次 send 的 created 应为 False
        print("RESULT", "PASS" if ("17" in a3 and created2 is False and created3 is False and c1b.local_id == 1 and c2.session_id != c1.session_id) else "CHECK")
    except Exception as e:
        print("FAILED", type(e).__name__, str(e)[:1500])
        raise
    finally:
        await core.close()
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
