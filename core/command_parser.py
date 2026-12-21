"""/db 指令参数解析器（纯函数，不依赖 astrbot，便于单元测试）。

用法：
  /db <问题>                        在当前会话提问（无会话自动创建）
  /db new | reset | 重置 | 新会话    开启新会话（旧会话保留，可按 id 切回）
  /db list | 列表 | 状态 | session   查看会话列表
  /db switch <id> | 切换 <id>       按本地 id 切换会话
  /db switch（无参）                 显示会话列表
  /db help | 帮助                   查看帮助
  /db login                        提示使用 /db登录（扫码登录）
"""

SUBCOMMAND_ALIASES = {
    "new": "new", "reset": "new", "重置": "new", "新会话": "new", "重新开始": "new",
    "list": "list", "列表": "list", "会话列表": "list", "sessions": "list",
    "session": "list", "状态": "list", "会话": "list", "info": "list", "查看": "list",
    "switch": "switch", "切换": "switch",
    "help": "help", "帮助": "help", "帮助文档": "help",
    "login": "login", "登录": "login",
}


def _parse_switch_target(tokens):
    """解析 switch 的目标参数（本地 id）。无有效目标返回 {}。"""
    if len(tokens) < 2:
        return {}
    cand = tokens[1]
    if cand.isdigit():
        return {"local_id": int(cand)}
    return {}


def parse_db_command(raw: str):
    """解析 /db 后的参数，返回 (action, payload)。

    action: "usage" | "help" | "send" | "new" | "list" | "switch" | "login"
    payload:
      - send:   {"text": str}
      - switch: {"local_id": int} 或 {}
      - 其余:   {}
    """
    q = (raw or "").strip()
    if not q:
        return "usage", {}

    tokens = q.split()
    # 兼容旧 AIS 插件的 -v 旗标：剥离但不产生任何效果，避免把它当问题发给模型。
    tokens = [t for t in tokens if t not in ("-v", "--vision")]
    rest = " ".join(tokens).strip()
    if not rest:
        return "usage", {}

    first = tokens[0].lower() if tokens else ""
    action = SUBCOMMAND_ALIASES.get(first)
    if action:
        if action == "switch":
            return "switch", _parse_switch_target(tokens)
        return action, {}

    return "send", {"text": rest}
