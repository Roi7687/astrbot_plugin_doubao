"""豆包 SSE 解析器纯函数测试（不访问网络）。"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.sse_protocol import (
    describe_stream_error,
    parse_completion_stream,
    parse_sse_frames,
    repair_mojibake,
)


def frame(event, data, fid="0"):
    return f"id: {fid}\nevent: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def test_frames():
    raw = "id: 1\r\nevent: A\r\ndata: one\r\ndata: two\r\n\r\n: comment\n\nevent: B\ndata: {}\n\n"
    fs = parse_sse_frames(raw)
    assert len(fs) == 2, fs
    assert fs[0].id == "1" and fs[0].event == "A" and fs[0].data == "one\ntwo", fs
    assert fs[1].event == "B" and fs[1].data == "{}", fs


def test_mojibake():
    original = "当前服务访问频繁，请稍后重试"
    garbled = original.encode("utf-8").decode("latin1")
    assert repair_mojibake(garbled) == original
    assert repair_mojibake(original) == original
    assert repair_mojibake("ordinary ascii") == "ordinary ascii"


def test_success_stream():
    raw = "".join(
        [
            frame("SSE_HEARTBEAT", {}, "0"),
            frame("SSE_ACK", {"ack_client_meta": {"conversation_id": "123456789012345"}, "query_list": [{"question_id": "q-1"}]}, "0"),
            frame(
                "STREAM_MSG_NOTIFY",
                {
                    "message": {"message_id": "m-1"},
                    "content": {
                        "content_block": [
                            {"block_type": 10000, "block_id": "b1", "parent_id": "", "content": {"text_block": {"text": "你好"}}}
                        ]
                    },
                },
                "1",
            ),
            frame(
                "STREAM_CHUNK",
                {"patch_op": [{"patch_value": {"block_type": 10000, "block_id": "b1", "parent_id": "", "content": {"text_block": {"text": "，世界"}}}}]},
                "2",
            ),
            frame("SSE_REPLY_END", {"end_type": 1}, "3"),
        ]
    )
    r = parse_completion_stream(raw)
    assert r.error_code is None, r
    assert r.text == "你好，世界", repr(r.text)
    assert r.ended is True
    assert r.conversation_id == "123456789012345"
    assert r.message_id == "m-1"
    assert "STREAM_CHUNK" in r.events and "SSE_HEARTBEAT" in r.events


def test_cumulative_chunk_not_duplicated():
    raw = frame("STREAM_MSG_NOTIFY", {"content": {"content_block": [{"block_type": 10000, "content": {"text_block": {"text": "你好"}}}]}}) + frame(
        "STREAM_CHUNK", {"block_type": 10000, "content": {"text_block": {"text": "你好，世界"}}}
    ) + frame("SSE_REPLY_END", {"end_type": 1})
    r = parse_completion_stream(raw)
    assert r.text == "你好，世界", repr(r.text)


def test_thinking_excluded_and_idless_delta():
    raw = frame(
        "STREAM_MSG_NOTIFY",
        {
            "content": {
                "content_block": [
                    {"block_type": 10040, "block_id": "think-shell", "parent_id": "", "content": {"thinking_block": {"streaming_title": "思考中"}}},
                    {"block_type": 10000, "block_id": "t1", "parent_id": "think-shell", "content": {"text_block": {"text": "不应出现的思考内容"}}},
                    {"block_type": 10000, "block_id": "a1", "parent_id": "", "content": {"text_block": {"text": "答案"}}},
                ]
            }
        },
    ) + frame("CHUNK_DELTA", {"text": "继续"}) + frame("SSE_REPLY_END", {"end_type": 1})
    r = parse_completion_stream(raw)
    assert "不应出现" not in r.text, repr(r.text)
    assert r.text == "答案继续", repr(r.text)


def test_thinking_shell_without_text_block_still_guards_idless_delta():
    raw = frame(
        "STREAM_MSG_NOTIFY",
        {
            "content": {
                "content_block": [
                    {
                        "block_type": 10040,
                        "block_id": "shell",
                        "parent_id": "",
                        "content": {"thinking_block": {"streaming_title": "思考中"}},
                    }
                ]
            }
        },
    ) + frame("CHUNK_DELTA", {"text": "这是私密思考，不能返回"}) + frame(
        "STREAM_CHUNK",
        {"block_type": 10000, "block_id": "a1", "parent_id": "", "content": {"text_block": {"text": "公开答案"}}},
    ) + frame("SSE_REPLY_END", {"end_type": 1})
    r = parse_completion_stream(raw)
    assert r.text == "公开答案", repr(r.text)


def test_stream_error_710022002():
    raw = frame("SSE_HEARTBEAT", {}) + frame("STREAM_ERROR", {"error_code": 710022002, "error_msg": "当前服务访问频繁，请稍后重试", "extra": {"ack": "1"}}) + frame("SSE_REPLY_END", {"end_type": 3})
    r = parse_completion_stream(raw)
    assert r.text == ""
    assert r.error_code == 710022002
    assert r.error_message == "当前服务访问频繁，请稍后重试"
    assert "访问频繁" in describe_stream_error(r)


def test_describe_error_cases():
    r = parse_completion_stream(frame("STREAM_ERROR", {"error_code": 710022004, "error_msg": "x", "extra": {"decision": {"type": "verify", "subtype": "slide"}}}))
    assert "人机验证" in describe_stream_error(r), describe_stream_error(r)
    r = parse_completion_stream(frame("STREAM_ERROR", {"error_code": 710022004, "error_msg": "x", "extra": {}}))
    assert "限流" in describe_stream_error(r), describe_stream_error(r)
    r = parse_completion_stream(frame("STREAM_ERROR", {"error_code": 710020702, "error_msg": "system error"}))
    assert "710020702" in describe_stream_error(r)


def test_incomplete_stream_has_no_ended():
    r = parse_completion_stream(frame("STREAM_MSG_NOTIFY", {"content": {"content_block": [{"block_type": 10000, "content": {"text_block": {"text": "半截"}}}]}}))
    assert r.text == "半截"
    assert r.ended is False


def test_full_msg_notify_alone_is_not_answer():
    # 当前网页端还会发 FULL_MSG_NOTIFY；它不应被当成正文（STREAM_MSG_NOTIFY 才是）
    r = parse_completion_stream(frame("FULL_MSG_NOTIFY", {"message": {"content": {"text_block": {"text": "history"}}}}) + frame("SSE_REPLY_END", {"end_type": 1}))
    assert r.text == "" and r.ended is True


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = []
    for fn in tests:
        try:
            fn()
        except Exception as e:
            failed.append((fn.__name__, repr(e)))
    if failed:
        for name, err in failed:
            print(f"FAIL {name}: {err}")
        print(f"SSE PROTOCOL: {len(failed)}/{len(tests)} FAILED")
        sys.exit(1)
    print(f"ALL {len(tests)} SSE PROTOCOL CHECKS PASSED")


if __name__ == "__main__":
    main()
