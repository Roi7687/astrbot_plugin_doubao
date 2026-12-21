"""DoubaoSessionCore._wait_for_answer 的流等待/错误优先级/重试单测（无浏览器、无网络）。"""
import asyncio
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import core.session_core as sc
from core.config import AuthError, ConversationError, DoubaoStreamError
from core.sse_protocol import CompletionResult


class WaitCore(sc.DoubaoSessionCore):
    def __init__(self, gate=("", "")):
        self.gate = gate
        super().__init__()

    async def _read_ui_gate(self):
        return self.gate


def completed_capture(result=None, read_error=""):
    async def make():
        return sc._StreamCapture(result=result, read_error=read_error)
    return asyncio.create_task(make())


def err(code, msg=""):
    return CompletionResult(error_code=code, error_message=msg or str(code), error_extra={})


async def main():
    tmp = tempfile.mkdtemp(prefix="doubao_wait_test_")
    old_conv = sc.CONVERSATIONS_FILE
    old_quiet = sc.RESPONSE_QUIET_SECONDS
    old_appear = sc.COMPLETION_APPEAR_TIMEOUT_SECONDS
    sc.CONVERSATIONS_FILE = os.path.join(tmp, "conversations.json")
    sc.RESPONSE_QUIET_SECONDS = 0.08
    try:
        core = WaitCore()

        # 1. 成功流直接返回文本
        t = completed_capture(CompletionResult(text="你好", ended=True, events=["SSE_REPLY_END"]))
        ans = await asyncio.wait_for(core._wait_for_answer([t], True), 1)
        assert ans == "你好", repr(ans)

        # 2. 错误码优先级：710020702(系统重放错误) + 710022002 同时存在 → 展示 710022002
        tasks = [completed_capture(err(710020702)), completed_capture(err(710022002))]
        try:
            await asyncio.wait_for(core._wait_for_answer(tasks, True), 2)
            raise AssertionError("应抛 DoubaoStreamError")
        except DoubaoStreamError as e:
            assert e.code == 710022002, e.code
            assert "访问频繁" in str(e), str(e)
            assert "/db登录" in str(e), str(e)

        # 3. 第一个流报 710022002，稍后自动重试流成功 → 返回成功文本（模拟真实网页自动重放）
        tasks = [completed_capture(err(710022002))]
        async def append_success():
            await asyncio.sleep(0.03)
            tasks.append(completed_capture(CompletionResult(text="最终回答", ended=True)))
        asyncio.create_task(append_success())
        ans = await asyncio.wait_for(core._wait_for_answer(tasks, True), 2)
        assert ans == "最终回答", repr(ans)

        # 4. 只有不完整流（无 SSE_REPLY_END）→ ConversationError，不返回半截
        tasks = [completed_capture(CompletionResult(text="半截", ended=False))]
        try:
            await asyncio.wait_for(core._wait_for_answer(tasks, True), 2)
            raise AssertionError("应抛 ConversationError")
        except ConversationError as e:
            assert "提前结束" in str(e), str(e)

        # 5. 完全没捕获到流，页面弹出登录窗口 → AuthError（快速失败）
        sc.COMPLETION_APPEAR_TIMEOUT_SECONDS = 0.05
        core_login = WaitCore(("login", ""))
        try:
            await asyncio.wait_for(core_login._wait_for_answer([], False), 1.5)
            raise AssertionError("应抛 AuthError")
        except AuthError:
            pass

        # 6. 没捕获到流但页面有风控 toast → ConversationError 带 toast 文案
        sc.COMPLETION_APPEAR_TIMEOUT_SECONDS = 0.05
        core_risk = WaitCore(("risk", "当前服务访问频繁，请稍后重试"))
        try:
            await asyncio.wait_for(core_risk._wait_for_answer([], True), 1.5)
            raise AssertionError("应抛 ConversationError")
        except ConversationError as e:
            assert "当前服务访问频繁" in str(e) and "/db登录" in str(e), str(e)

        print("ALL WAIT LOGIC CHECKS PASSED")
    finally:
        sc.CONVERSATIONS_FILE = old_conv
        sc.RESPONSE_QUIET_SECONDS = old_quiet
        sc.COMPLETION_APPEAR_TIMEOUT_SECONDS = old_appear
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
