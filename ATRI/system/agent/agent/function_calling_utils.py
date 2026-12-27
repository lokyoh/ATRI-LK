from __future__ import annotations

import time

from ATRI.adapter.channel import SendResult, not_sent


async def send_markdown_document(
    data, payload: dict, *, apply_hooks: bool = True
) -> tuple[str, SendResult]:
    """把 ``{title, body}`` 渲染成卡片并发出去，返回 ``(md 文件名, 发送结果)``。

    真正的协议选择与失败回落交给 ``sender.send_markdown``（S3 的通道契约）：
    QQ 官方发卡片、OneBot 渲染成图片，卡片失败自动回落纯文本。
    """
    from ..service import plugin

    body = str(payload.get("body") or "").strip()
    title = str(payload.get("title") or "").strip()
    document = f"# {title}\n\n{body}" if title else body

    md_file = f"{time.time()}.md"
    md_path = plugin.get_path() / "chat" / str(data.chat_id) / "md" / md_file
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(document, encoding="utf-8")

    send_markdown = getattr(data.sender, "send_markdown", None)
    if send_markdown is None:
        result = not_sent("发送通道不支持 Markdown")
    else:
        try:
            result = await send_markdown(document, apply_hooks=apply_hooks)
        except TypeError:
            result = await send_markdown(document)
    if result.sent:
        md_ref = getattr(data.sender, "md_refs", None)
        if isinstance(md_ref, list):
            md_ref.append((md_file, document))
    return md_file, result
