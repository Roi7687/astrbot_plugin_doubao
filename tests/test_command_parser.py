"""/db 指令解析器单元测试（纯函数，无第三方依赖）。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.command_parser import parse_db_command

CASES = [
    ("", "usage", {}),
    ("   ", "usage", {}),
    ("-v", "usage", {}),
    ("--vision", "usage", {}),
    ("你好", "send", {"text": "你好"}),
    ("  今天有什么大新闻  ", "send", {"text": "今天有什么大新闻"}),
    ("-v 描述这张图", "send", {"text": "描述这张图"}),
    ("-t", "send", {"text": "-t"}),
    ("-v -t", "send", {"text": "-t"}),
    ("解释量子纠缠", "send", {"text": "解释量子纠缠"}),
    ("new", "new", {}),
    ("NEW", "new", {}),
    ("reset", "new", {}),
    ("重置", "new", {}),
    ("新会话", "new", {}),
    ("重新开始", "new", {}),
    ("new是什么", "send", {"text": "new是什么"}),
    ("list", "list", {}),
    ("列表", "list", {}),
    ("状态", "list", {}),
    ("session", "list", {}),
    ("sessions", "list", {}),
    ("查看", "list", {}),
    ("switch", "switch", {}),
    ("切换", "switch", {}),
    ("switch 2", "switch", {"local_id": 2}),
    ("switch abc", "switch", {}),
    ("switch 003", "switch", {"local_id": 3}),
    ("help", "help", {}),
    ("帮助", "help", {}),
    ("login", "login", {}),
    ("登录", "login", {}),
]


def main():
    failed = 0
    for raw, exp_action, exp_payload in CASES:
        action, payload = parse_db_command(raw)
        if action != exp_action or payload != exp_payload:
            failed += 1
            print(f"FAIL: {raw!r} -> ({action!r}, {payload!r}), expected ({exp_action!r}, {exp_payload!r})")
    if failed:
        print(f"COMMAND PARSER: {failed}/{len(CASES)} FAILED")
        sys.exit(1)
    print(f"ALL {len(CASES)} COMMAND PARSER CHECKS PASSED")


if __name__ == "__main__":
    main()
