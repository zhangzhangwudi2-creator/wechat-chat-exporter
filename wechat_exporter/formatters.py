"""Multi-format chat exporters (TXT, Markdown, JSON) and combined file appender."""
from datetime import datetime
import json
from pathlib import Path


def format_messages_text(messages: list[dict]) -> str:
    """Format message dicts into clean readable plain text."""
    lines = []
    for m in messages:
        body = "\n".join(m.get("texts", [])).strip()
        if not body:
            continue
        sender, ts = m.get("sender", "").strip(), m.get("time", "").strip()
        if ts and sender:
            lines.append(f"[{ts}] {sender}: {body}")
        elif ts:
            lines.append(f"[{ts}] {body}")
        elif sender:
            lines.append(f"{sender}: {body}")
        else:
            lines.append(body)
    return "\n".join(lines)


def format_messages_markdown(messages: list[dict], title: str = "") -> str:
    """Format message dicts as readable Markdown."""
    heading = title.strip() or "聊天记录导出"
    senders = list(dict.fromkeys(m.get("sender", "").strip() for m in messages if m.get("sender", "").strip()))
    lines = [
        f"# {heading}",
        "",
        f"- 导出时间: {datetime.now():%Y-%m-%d %H:%M:%S}",
        f"- 消息条数: {len(messages)}",
        f"- 发言人: {', '.join(senders) if senders else '未识别'}",
        "",
    ]
    for m in messages:
        body = "\n".join(m.get("texts", [])).strip()
        if not body:
            continue
        sender = m.get("sender", "").strip() or "未知"
        ts = m.get("time", "").strip()
        prefix = f"**[{ts}] {sender}**: " if ts else f"**{sender}**: "
        body_lines = body.splitlines()
        if len(body_lines) == 1:
            lines.append(f"- {prefix}{body_lines[0]}")
        else:
            lines.append(f"- {prefix}")
            lines.extend(f"  {ln}" for ln in body_lines)
    return "\n".join(lines)


def format_messages_json(messages: list[dict], title: str = "") -> str:
    """Format message dicts as structured UTF-8 JSON."""
    clean_msgs = [
        {
            "sender": m.get("sender", "").strip(),
            "time": m.get("time", "").strip(),
            "texts": [str(t) for t in m.get("texts", []) if str(t).strip()],
        }
        for m in messages
        if "\n".join(m.get("texts", [])).strip()
    ]
    senders = list(dict.fromkeys(m["sender"] for m in clean_msgs if m["sender"]))
    payload = {
        "title": title.strip(),
        "exported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "senders": senders,
        "message_count": len(clean_msgs),
        "messages": clean_msgs,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def format_messages(messages: list[dict], export_format: str = "txt", title: str = "") -> tuple[str, str]:
    """Dispatch formatting by export_format ('txt' | 'md' | 'json') -> (content, ext)."""
    fmt = (export_format or "txt").strip().lower()
    if fmt in {"md", "markdown"}:
        return format_messages_markdown(messages, title=title), "md"
    if fmt == "json":
        return format_messages_json(messages, title=title), "json"
    return format_messages_text(messages), "txt"


def append_to_combined_file(combined_path: Path, title: str, messages: list[dict], export_format: str = "txt") -> str:
    """Append an exported segment cleanly to the combined output file."""
    combined_path.parent.mkdir(parents=True, exist_ok=True)
    fmt = (export_format or "txt").strip().lower()
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if fmt == "json":
        record = json.loads(format_messages_json(messages, title=title))
        with combined_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    elif fmt in {"md", "markdown"}:
        body = format_messages_markdown(messages, title=f"{title} ({ts})")
        with combined_path.open("a", encoding="utf-8") as fh:
            fh.write(f"\n---\n\n{body}\n")
    else:
        text = format_messages_text(messages).strip()
        block = f"\n===== 导出片段 [{ts}] (来源: {title}, 共 {len(messages)} 条) =====\n{text}\n"
        with combined_path.open("a", encoding="utf-8") as fh:
            fh.write(block)
    return str(combined_path)
