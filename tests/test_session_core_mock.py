"""DoubaoSessionCore 的多会话 / 持久化 / 空闲清理测试（mock 掉浏览器）。"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.session_core as sc

TMP = tempfile.mkdtemp(prefix="doubao_session_mock_")
sc.CONVERSATIONS_FILE = os.path.join(TMP, "conversations.json")


class FakeCore(sc.DoubaoSessionCore):
    def __init__(self, fail_ids=()):
        self._new_counter = 0
        self.fail_ids = set(fail_ids)
        self.uploaded_paths = []
        self.deleted_ids = []
        super().__init__()
        self.page = types.SimpleNamespace(url="https://www.doubao.com/chat/")

    async def _create_conversation(self):
        self._new_counter += 1
        self.page = types.SimpleNamespace(url="https://www.doubao.com/chat/")
        return sc.Conversation(created_at=time.time(), last_active=time.time(), url="https://www.doubao.com/chat")

    async def _goto_session(self, conv):
        if conv.local_id in self.fail_ids:
            raise sc.ConversationError("模拟页面已失效")
        self.page = types.SimpleNamespace(url=conv.url or "https://www.doubao.com/chat/")

    async def _send_query(self, text):
        cid = f"local_{self.current_id}"
        self.page = types.SimpleNamespace(url=f"https://www.doubao.com/chat/{cid}")
        return "回答:" + text

    async def _upload_images(self, paths):
        self.uploaded_paths = list(paths)

    async def _delete_session_best_effort(self, conv):
        self.deleted_ids.append(conv.local_id)
        return True


def load_json():
    with open(sc.CONVERSATIONS_FILE, encoding="utf-8") as f:
        return json.load(f)


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


async def main():
    try:
        # 1. 初始状态
        core = FakeCore()
        check(core.conversations == {} and core.next_id == 1 and core.current_id is None, "初始状态错误")

        # 2. 首问自动建会话 #1；URL/会话 id 在发送后回写
        created, answer = await core.send_message("Q1")
        check(created is True and answer == "回答:Q1", "首问结果")
        conv1 = core.current_conversation
        check(conv1.local_id == 1 and conv1.message_count == 1, "会话 #1 元数据")
        check(conv1.session_id == "local_1" and conv1.url.endswith("/chat/local_1"), "会话 URL 回写")
        check(core.next_id == 2, "next_id")
        s = core.conversation_summary(1)
        check(s["exists"] and s["is_current"] and s["message_count"] == 1, "摘要")
        check("mode" not in s, "摘要不应有旧 mode 字段")

        # 3. 同会话第二问：复用，不新建
        created, answer = await core.send_message("Q2")
        check(created is False and answer == "回答:Q2", "第二问结果")
        check(conv1.message_count == 2 and core.next_id == 2, "第二问复用与计数")

        # 4. 新建 #2，旧会话保留；切换回 #1
        conv2 = await core.new_conversation()
        check(conv2.local_id == 2 and core.current_id == 2, "新建 #2")
        check(core.next_id == 3 and 1 in core.conversations, "旧会话保留")
        got, rebuilt = await core.switch_conversation(1)
        check(got.local_id == 1 and rebuilt is False and core.current_id == 1, "切换 #1")
        try:
            await core.switch_conversation(99)
            raise AssertionError("切换到不存在 id 应报错")
        except sc.ConversationError:
            pass

        # 5. 持久化后再加载：会话、current_id、next_id 保留
        core2 = FakeCore()
        check(set(core2.conversations) == {1, 2}, f"持久化会话: {core2.conversations}")
        check(core2.current_id == 1 and core2.next_id == 3, "持久化 current/next_id")
        check(core2.conversations[1].message_count == 2, "持久化消息数")

        # 6. 空闲销毁：未超时不动，超时后移除记录；全部清空后 id 归 1
        check(await core2.destroy_conversation(2) is False, "未空闲不应销毁")
        core2.conversations[2].last_active = time.time() - sc.IDLE_TIMEOUT_SECONDS - 10
        check(await core2.destroy_conversation(2) is True, "空闲会话应销毁")
        check(2 not in core2.conversations and core2.current_id == 1, "销毁后记录/current")
        check(2 in core2.deleted_ids, "空闲会话应调用服务端删除")
        core2.conversations[1].last_active = time.time() - sc.IDLE_TIMEOUT_SECONDS - 10
        check(await core2.destroy_conversation(1) is True, "销毁当前会话")
        check(1 in core2.deleted_ids, "当前空闲会话也应调用服务端删除")
        check(core2.conversations == {} and core2.current_id is None and core2.next_id == 1, "全部销毁归 1")
        saved = load_json()
        check(saved["conversations"] == {} and saved["next_id"] == 1, "销毁后落盘")

        # 7. 没有存活会话后，新会话从 #1 重新开始
        created, _ = await core2.send_message("Q3")
        check(created is True and core2.current_conversation.local_id == 1, "id 归 1 后新建")

        # 8. 页面失效时切换会重建同一本地 id
        core3 = FakeCore(fail_ids={1})
        # 先手工登记一个旧会话记录（避免受前面文件影响）
        old = sc.Conversation(local_id=1, session_id="old_dead", url="https://www.doubao.com/chat/old_dead", created_at=10.0, last_active=time.time())
        core3.conversations = {1: old}
        core3.current_id = 1
        core3.next_id = 2
        conv_new, rebuilt = await core3.switch_conversation(1)
        check(rebuilt is True and conv_new.local_id == 1 and conv_new.message_count == 0, "失效重建")
        check(conv_new.created_at == 10.0, "重建保留 created_at")
        check(core3.conversations[1] is conv_new, "重建覆盖同一 id")

        # 9. URL 解析
        check(sc.extract_chat_id("https://www.doubao.com/chat/local_123456") == "local_123456", "local id 解析")
        check(sc.extract_chat_id("https://www.doubao.com/chat/123456789012345?x=1") == "123456789012345", "数字 id 解析")
        check(sc.extract_chat_id("https://www.doubao.com/chat/?from_logout=1") == "", "首页无 id")
        check(sc.extract_chat_id("https://www.doubao.com/chat") == "", "无斜杠首页无 id")

        print("ALL SESSION CORE MOCK CHECKS PASSED")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
