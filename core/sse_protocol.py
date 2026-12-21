"""豆包网页端 /chat/completion SSE 的纯 Python 解析器（不依赖浏览器，可单测）。

豆包成功时返回的文本不只在一种帧里：开头常由 ``STREAM_MSG_NOTIFY`` 携带，
后续增量在 ``STREAM_CHUNK`` / ``CHUNK_DELTA``。只读其中一个会吞字或重复；
本模块按块类型区分「正文」与「深度思考内容」，并按最终 ``SSE_REPLY_END``
判断流是否完整结束。

兼容性：字段依据 2026-12 豆包网页端（以及公开客户端 dsh-connect-doubao
的协议研究）实现；遇到未知帧会忽略并保留事件名，不把未知文本当答案。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

THINKING_BLOCK_TYPE = 10040
IMAGE_BLOCK_TYPE = 2074


@dataclass
class SSEFrame:
    id: str = ""
    event: str = ""
    data: str = ""


@dataclass
class CompletionResult:
    text: str = ""
    ended: bool = False
    error_code: int | None = None
    error_message: str = ""
    error_extra: dict = field(default_factory=dict)
    events: list[str] = field(default_factory=list)
    conversation_id: str = ""
    message_id: str = ""


def repair_mojibake(text: str) -> str:
    """修复 Chromium 将无 charset 的 SSE 正文按 cp1252 解码导致的乱码。

    Playwright 的 response.body() 对 text/event-stream 返回的字节可能是
    「原始 UTF-8 → 被按 cp1252 显示 → 再 UTF-8 编码」的字符串。只对可逆的
    内容做修复；正常中文/无法映射的字符原样返回，绝不破坏正文。
    """
    if not text:
        return text
    try:
        raw = bytearray()
        for ch in text:
            code = ord(ch)
            if code < 256:
                raw.append(code)
            else:
                raw.extend(ch.encode("cp1252"))
        return raw.decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text


def parse_sse_frames(text: str) -> list[SSEFrame]:
    """把标准 SSE 文本切为帧（按空行分隔，忽略注释行，支持多行 data:）。"""
    frames: list[SSEFrame] = []
    if not text:
        return frames
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    for block in re.split(r"\n\n+", text):
        frame = SSEFrame()
        data_lines: list[str] = []
        for line in block.split("\n"):
            if not line or line.startswith(":"):
                continue
            field_name, sep, value = line.partition(":")
            if sep and value.startswith(" "):
                value = value[1:]
            if field_name == "id":
                frame.id = value
            elif field_name == "event":
                frame.event = value
            elif field_name == "data":
                data_lines.append(value)
        if frame.event or data_lines:
            frame.data = "\n".join(data_lines)
            frames.append(frame)
    return frames


def _new_block_state() -> dict:
    return {"thinking_ids": set(), "active_target": None}


def _collect_blocks(node, answer: list[str], state: dict, depth: int = 0) -> None:
    """从 STREAM_MSG_NOTIFY / STREAM_CHUNK 的 JSON 中收集**正文**文本片段。

    这部分忠实复刻豆包网页端/公开客户端的块结构处理：
    - block_type 10040 是深度思考容器，其子块不计入正文；
    - 其它 block_type 的 content.text_block.text 计入正文；
    - id 为空、顶层只有 {"text": ...} 的增量用 active_target 判断归属；
    - 未知结构继续递归。
    """
    if isinstance(node, list):
        for item in node:
            _collect_blocks(item, answer, state, depth)
        return
    if not isinstance(node, dict):
        return

    block_type = node.get("block_type")
    if isinstance(block_type, int) and not isinstance(block_type, bool):
        block_id = node.get("block_id")
        if not isinstance(block_id, str) or not block_id:
            block_id = None
        parent_id = node.get("parent_id")
        if not isinstance(parent_id, str):
            parent_id = ""
        thinking_ids = state["thinking_ids"]
        is_thinking = block_type == THINKING_BLOCK_TYPE or (
            bool(parent_id) and parent_id in thinking_ids
        )
        if block_type == THINKING_BLOCK_TYPE and block_id is not None:
            thinking_ids.add(block_id)
        if block_type == IMAGE_BLOCK_TYPE:
            state["active_target"] = "answer"

        content = node.get("content")
        content = content if isinstance(content, dict) else {}
        text_block = content.get("text_block")
        text = text_block.get("text") if isinstance(text_block, dict) else None
        if is_thinking:
            # 不返回私密推理。active_target 仍按网页协议更新——即使这个思考容器
            # 只有 thinking_block、没有 text_block，后续无 id 的 CHUNK_DELTA
            # 也必须归到 thinking，而不能漏进正文。
            if isinstance(text, str) and text and node.get("is_finish") is not True:
                state["active_target"] = "thinking"
            elif block_type != THINKING_BLOCK_TYPE and node.get("is_finish") is not True:
                state["active_target"] = "thinking"
            elif (
                block_type == THINKING_BLOCK_TYPE
                and state["active_target"] is None
                and node.get("is_finish") is not True
            ):
                state["active_target"] = "thinking"
        else:
            if isinstance(text, str) and text:
                answer.append(text)
            if "text_block" in content:
                state["active_target"] = "answer"
    else:
        text = node.get("text")
        if (
            isinstance(text, str)
            and text
            and "content_block" not in node
            and "message" not in node
            and "icon_url" not in node
        ):
            item_id = node.get("id")
            if isinstance(item_id, str) or (depth == 0 and "block_type" not in node):
                is_thinking_text = (
                    item_id in state["thinking_ids"]
                    if isinstance(item_id, str)
                    else state["active_target"] == "thinking"
                )
                if not is_thinking_text:
                    answer.append(text)
                return

    for value in node.values():
        _collect_blocks(value, answer, state, depth + 1)


def _assemble_reply_text(notify_text: str, chunk_text: str) -> str:
    """拼合通知里的开头文本与后续增量，避免累计式流被重复拼接。"""
    if not notify_text:
        return chunk_text
    if not chunk_text:
        return notify_text
    if chunk_text.startswith(notify_text):
        return chunk_text
    return notify_text + chunk_text


def parse_completion_stream(raw_text: str) -> CompletionResult:
    """解析一次 /chat/completion 的完整 SSE 响应体。

    若出现 STREAM_ERROR，结果中带 error_code/error_message/error_extra，
    此时 text 为空（不返回半截回答）。``ended`` 只有在看到 SSE_REPLY_END
    后才为 True；调用方应把未结束的有文本流视为「回复不完整」。
    """
    result = CompletionResult()
    text = repair_mojibake(raw_text or "")
    notify_parts: list[str] = []
    chunk_parts: list[str] = []
    answer: list[str] = []
    state = _new_block_state()
    seen_events: set[str] = set()

    for frame in parse_sse_frames(text):
        name = frame.event
        if name and name not in seen_events:
            seen_events.add(name)
            result.events.append(name)
        if not frame.data:
            continue
        try:
            payload = json.loads(frame.data)
        except Exception:
            continue

        if name == "STREAM_ERROR":
            if isinstance(payload, dict):
                code = payload.get("error_code")
                try:
                    code = int(code) if code is not None else None
                except Exception:
                    code = None
                result.error_code = code
                result.error_message = str(payload.get("error_msg") or "unknown stream error")
                extra = payload.get("extra")
                result.error_extra = extra if isinstance(extra, dict) else {}
            return result

        if name == "SSE_ACK" and isinstance(payload, dict):
            meta = payload.get("ack_client_meta")
            if isinstance(meta, dict):
                cid = meta.get("conversation_id")
                if isinstance(cid, (str, int)) and str(cid):
                    result.conversation_id = str(cid)
            qlist = payload.get("query_list")
            if isinstance(qlist, list) and qlist and isinstance(qlist[0], dict):
                qid = qlist[0].get("question_id")
                if isinstance(qid, (str, int)) and str(qid):
                    result.message_id = str(qid)
            continue

        if name in ("FULL_MSG_NOTIFY", "STREAM_MSG_NOTIFY") and isinstance(payload, dict):
            message = payload.get("message")
            if isinstance(message, dict):
                mid = message.get("message_id")
                if isinstance(mid, (str, int)) and str(mid):
                    result.message_id = str(mid)
            if name == "STREAM_MSG_NOTIFY":
                answer = []
                content = payload.get("content")
                blocks = content.get("content_block") if isinstance(content, dict) else None
                _collect_blocks(blocks, answer, state)
                notify_parts.extend(p for p in answer if p)
            continue

        if name in ("STREAM_CHUNK", "CHUNK_DELTA"):
            answer = []
            _collect_blocks(payload, answer, state)
            chunk_parts.extend(p for p in answer if p)
            continue

        if name == "SSE_REPLY_END":
            result.ended = True
            continue

    result.text = _assemble_reply_text("".join(notify_parts), "".join(chunk_parts)).strip()
    return result


def describe_stream_error(result: CompletionResult) -> str:
    """把 STREAM_ERROR 转为给聊天用户看的可操作提示。"""
    code = result.error_code
    msg = (result.error_message or "").strip()
    decision = result.error_extra.get("decision") if isinstance(result.error_extra, dict) else None
    if code == 710022002:
        base = "豆包提示当前服务访问频繁，请稍后重试"
    elif code == 710022004:
        if isinstance(decision, dict) and (
            decision.get("type") == "verify" or decision.get("subtype") == "slide"
        ):
            base = "豆包要求人机验证（滑块），请先在豆包网页手动完成验证并稍后再试"
        elif decision:
            base = "豆包风控拦截了本次请求"
        else:
            base = "豆包上游限流（710022004），请过几分钟再试或换一个模型/模式"
    elif code == 710020702:
        base = "豆包系统错误（710020702），通常为风控后的自动重试失败，请稍后重试"
    else:
        base = f"豆包回复失败（{code if code is not None else '未知错误'}）：{msg or '未知错误'}"
    if msg and code not in (710022002, 710022004, 710020702):
        return base
    return base
