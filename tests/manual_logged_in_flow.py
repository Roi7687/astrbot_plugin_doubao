"""已登录态真实多轮测试（需要先扫码生成 auth_state.json；会真实调用豆包）。"""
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

TMP = tempfile.mkdtemp(prefix="doubao_logged_in_flow_")
sc.CONVERSATIONS_FILE = os.path.join(TMP, "conversations.json")


async def main():
    if not os.path.exists(STATE_FILE):
        print("NO_AUTH_STATE: 先运行 manual_login_live.py 并扫码。")
        return
    core = sc.DoubaoSessionCore()
    try:
        t = time.time()
        created, a1 = await core.send_message("请只回复数字：7+8等于几？")
        c1 = core.current_conversation
        print("TURN1", round(time.time() - t, 1), "created=", created, "answer=", repr(a1[:200]), "session_id=", c1.session_id if c1 else None)
        print("URL1", core.page.url if core.page else None)
        t = time.time()
        created2, a2 = await core.send_message("把刚才的结果乘以 2，只回复数字。")
        c2 = core.current_conversation
        print("TURN2", round(time.time() - t, 1), "created=", created2, "answer=", repr(a2[:200]), "session_id=", c2.session_id if c2 else None)
        print("SAME_CONVERSATION", bool(c1 and c2 and c1.local_id == c2.local_id and c1.session_id == c2.session_id))
        print("MESSAGE_COUNT", c2.message_count if c2 else None)
        print("URL2", core.page.url if core.page else None)
        # 仅把通过/失败结果写成一行，方便解析；不输出任何 cookie/凭证
        ok = created is True and not created2 and c1 and c2 and c1.local_id == c2.local_id and c1.session_id == c2.session_id and c2.message_count == 2
        print("RESULT", "PASS" if ok else "CHECK", "A1=", repr(a1[:80]), "A2=", repr(a2[:80]))
    except Exception as e:
        print("FAILED", type(e).__name__, str(e)[:1500])
        raise
    finally:
        await core.close()
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
