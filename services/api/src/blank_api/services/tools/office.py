"""原生办公文档工具：直接读写 Word / Excel / PPT / PDF，不依赖模型现写脚本。"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

from blank_api.models.task import FileChange
from blank_api.services.tools.base import ToolContext, ToolDefinition, ToolOutcome, fail, ok
from blank_api.services.tools.patch import write_backup
from blank_api.services.workspace import resolve_inside

SUPPORTED_READ_EXTS = frozenset({".docx", ".xlsx", ".pptx", ".pdf"})
SUPPORTED_WRITE_EXTS = frozenset({".docx", ".xlsx", ".pptx"})
MAX_READ_CHARS = 24_000


def _read_docx(target: Path, max_chars: int) -> dict[str, Any]:
    from docx import Document

    doc = Document(str(target))
    lines: list[str] = []
    for p in doc.paragraphs:
        text = p.text.strip()
        if text:
            lines.append(text)
    for idx, table in enumerate(doc.tables, start=1):
        lines.append(f"\n[表格 {idx}]")
        for row in table.rows:
            cells = [c.text.strip().replace("\n", " ") for c in row.cells]
            lines.append(" | ".join(cells))
    joined = "\n".join(lines)
    truncated = len(joined) > max_chars
    return {
        "format": "docx",
        "paragraphs": len(doc.paragraphs),
        "tables": len(doc.tables),
        "truncated": truncated,
        "content": joined[:max_chars],
    }


def _read_xlsx(target: Path, max_chars: int) -> dict[str, Any]:
    from openpyxl import load_workbook

    wb = load_workbook(filename=str(target), read_only=True, data_only=True)
    lines: list[str] = []
    try:
        for name in wb.sheetnames:
            ws = wb[name]
            lines.append(f"## 工作表: {name}")
            for row in ws.iter_rows(values_only=True):
                if any(cell is not None for cell in row):
                    lines.append(" | ".join("" if c is None else str(c) for c in row))
    finally:
        wb.close()
    joined = "\n".join(lines)
    truncated = len(joined) > max_chars
    return {
        "format": "xlsx",
        "sheets": list(wb.sheetnames),
        "truncated": truncated,
        "content": joined[:max_chars],
    }


def _read_pptx(target: Path, max_chars: int) -> dict[str, Any]:
    from pptx import Presentation

    prs = Presentation(str(target))
    lines: list[str] = []
    for idx, slide in enumerate(prs.slides, start=1):
        lines.append(f"## 第 {idx} 页")
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                text = shape.text_frame.text.strip()
                if text:
                    lines.append(text)
    joined = "\n".join(lines)
    truncated = len(joined) > max_chars
    return {
        "format": "pptx",
        "slides": len(prs.slides),
        "truncated": truncated,
        "content": joined[:max_chars],
    }


def _read_pdf(target: Path, max_chars: int) -> dict[str, Any]:
    from pypdf import PdfReader

    reader = PdfReader(str(target))
    lines: list[str] = []
    for idx, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if text:
            lines.append(f"--- 第 {idx} 页 ---\n{text}")
    joined = "\n".join(lines)
    truncated = len(joined) > max_chars
    return {
        "format": "pdf",
        "pages": len(reader.pages),
        "truncated": truncated,
        "content": joined[:max_chars],
    }


def _sync_doc_read(root: Path, rel_path: str, max_chars: int) -> dict[str, Any]:
    target = resolve_inside(root, rel_path)
    if not target.exists() or not target.is_file():
        raise FileNotFoundError(f"文件不存在：{rel_path}")
    ext = target.suffix.lower()
    if ext == ".docx":
        return _read_docx(target, max_chars)
    if ext == ".xlsx":
        return _read_xlsx(target, max_chars)
    if ext == ".pptx":
        return _read_pptx(target, max_chars)
    if ext == ".pdf":
        return _read_pdf(target, max_chars)
    raise ValueError(f"不支持读取的文档格式：{ext}，仅支持 {', '.join(sorted(SUPPORTED_READ_EXTS))}")


def _write_docx(target: Path, content: Any) -> int:
    from docx import Document

    doc = Document()
    lines = content if isinstance(content, list) else str(content).splitlines()
    count = 0
    for raw in lines:
        line = str(raw).rstrip()
        if line.startswith("# "):
            doc.add_heading(line[2:].strip(), level=1)
        elif line.startswith("## "):
            doc.add_heading(line[3:].strip(), level=2)
        elif line.startswith("### "):
            doc.add_heading(line[4:].strip(), level=3)
        elif line:
            doc.add_paragraph(line)
        count += 1
    doc.save(str(target))
    return count


def _write_xlsx(target: Path, content: Any) -> int:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    rows: list[list[Any]] = []
    if isinstance(content, list):
        rows = [list(r) if isinstance(r, (list, tuple)) else [r] for r in content]
    elif isinstance(content, str):
        stripped = content.strip()
        if stripped.startswith("["):
            parsed = json.loads(stripped)
            if isinstance(parsed, list):
                rows = [list(r) if isinstance(r, (list, tuple)) else [r] for r in parsed]
        if not rows:
            for line in stripped.splitlines():
                if "|" in line:
                    rows.append([cell.strip() for cell in line.split("|")])
                else:
                    rows.append([cell.strip() for cell in line.split(",")])
    for row in rows:
        ws.append(row)
    wb.save(str(target))
    return len(rows)


def _write_pptx(target: Path, content: Any) -> int:
    from pptx import Presentation

    prs = Presentation()
    slides_data: list[dict[str, Any]] = []
    if isinstance(content, list):
        slides_data = [item if isinstance(item, dict) else {"title": str(item), "bullets": []} for item in content]
    elif isinstance(content, str):
        stripped = content.strip()
        if stripped.startswith("["):
            parsed = json.loads(stripped)
            if isinstance(parsed, list):
                slides_data = [item if isinstance(item, dict) else {"title": str(item), "bullets": []} for item in parsed]
        if not slides_data:
            for chunk in stripped.split("\n---\n"):
                lines = [ln.strip() for ln in chunk.splitlines() if ln.strip()]
                if lines:
                    slides_data.append({"title": lines[0].lstrip("# ").strip(), "bullets": lines[1:]})

    layout = prs.slide_layouts[1] if len(prs.slide_layouts) > 1 else prs.slide_layouts[0]
    for item in slides_data:
        slide = prs.slides.add_slide(layout)
        if slide.shapes.title:
            slide.shapes.title.text = str(item.get("title") or "")
        bullets = item.get("bullets") or []
        if len(slide.placeholders) > 1 and bullets:
            tf = slide.placeholders[1].text_frame
            tf.text = str(bullets[0])
            for b in bullets[1:]:
                p = tf.add_paragraph()
                p.text = str(b)
    prs.save(str(target))
    return len(slides_data)


def _resolve_write_target(root: Path, rel_path: str) -> Path:
    root_resolved = root.resolve()
    target = (root_resolved / rel_path).resolve()
    if not target.is_relative_to(root_resolved) or target == root_resolved:
        raise ValueError(f"路径越界或非法：{rel_path}")
    return target


def _sync_doc_write(root: Path, rel_path: str, content: Any, task_id: str) -> dict[str, Any]:
    target = _resolve_write_target(root, rel_path)
    existed = target.exists()
    # 覆盖前先备份：结果面板的"可回滚"、证据包的 reversible 都以 backup_path 为准。
    # 与 edit_file/write_file 共用同一份备份落点，撤销时不必按工具分叉。
    backup_rel = write_backup(root, task_id, rel_path, target.read_bytes()) if existed else ""
    target.parent.mkdir(parents=True, exist_ok=True)
    ext = target.suffix.lower()
    if ext == ".docx":
        count = _write_docx(target, content)
        meta = {"format": "docx", "units": count}
    elif ext == ".xlsx":
        count = _write_xlsx(target, content)
        meta = {"format": "xlsx", "units": count}
    elif ext == ".pptx":
        count = _write_pptx(target, content)
        meta = {"format": "pptx", "units": count}
    else:
        raise ValueError(f"不支持写入的文档格式：{ext}，仅支持 {', '.join(sorted(SUPPORTED_WRITE_EXTS))}")
    return {
        **meta,
        "change_type": "modified" if existed else "created",
        "backup_path": backup_rel,
    }


async def _record_change(
    context: ToolContext, relative: str, change_type: str, backup_rel: str
) -> tuple[str, str]:
    """登记一次文档写入；返回 (change_id, 失败原因)。

    ``session_factory`` 为空只会出现在纯函数单测/非运行时入口，此时没有账本可写，
    但工具本身仍应成功——文件已经落盘，不能因为"没地方记账"把它报成失败。
    """
    if context.session_factory is None:
        return "", ""
    change_id = str(uuid.uuid4())
    try:
        async with context.session_factory() as session:
            session.add(
                FileChange(
                    id=change_id,
                    task_id=context.task_id,
                    path=relative,
                    change_type=change_type,
                    # 办公文档是二进制，没有可读的统一 diff；路径与备份才是事实。
                    diff="",
                    backup_path=backup_rel,
                )
            )
            await session.commit()
    except Exception as exc:  # noqa: BLE001 - 记账失败不能否定已经完成的写入
        return "", f"{exc.__class__.__name__}: {exc}"[:200]
    return change_id, ""


async def _doc_read(context: ToolContext, arguments: dict) -> ToolOutcome:
    rel_path = str(arguments.get("path") or "").strip()
    max_chars = max(500, min(int(arguments.get("max_chars") or MAX_READ_CHARS), 60_000))
    if not rel_path:
        return fail("invalid_arguments", "path 不能为空")
    try:
        result = await asyncio.to_thread(_sync_doc_read, context.root, rel_path, max_chars)
    except Exception as exc:
        return fail("error", f"读取办公文档失败：{exc}")
    return ok(result.pop("content", ""), path=rel_path, **result)


async def _doc_write(context: ToolContext, arguments: dict) -> ToolOutcome:
    rel_path = str(arguments.get("path") or "").strip()
    content = arguments.get("content")
    if not rel_path or content is None:
        return fail("invalid_arguments", "path 与 content 不能为空")
    try:
        result = await asyncio.to_thread(
            _sync_doc_write, context.root, rel_path, content, context.task_id
        )
    except Exception as exc:
        return fail("error", f"写入办公文档失败：{exc}")
    change_id, record_error = await _record_change(
        context, rel_path, str(result["change_type"]), str(result["backup_path"])
    )
    return ok(
        f"已写入文档：{rel_path}（{result['format']}，{result['units']} 项）",
        path=rel_path,
        format=result["format"],
        units=result["units"],
        change_type=result["change_type"],
        change_id=change_id,
        backup_path=result["backup_path"],
        reversible=result["change_type"] == "created" or bool(result["backup_path"]),
        **({"change_record_error": record_error} if record_error else {}),
    )


def office_tools() -> list[ToolDefinition]:
    return [
        ToolDefinition(
            name="doc_read",
            description="结构化读取办公文档（.docx/.xlsx/.pptx/.pdf）的文本、表格与页内容。",
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "工作区内的相对文件路径"},
                    "max_chars": {"type": "integer", "description": "最大返回字符数，默认 24000"},
                },
                "required": ["path"],
            },
            risk_level="low",
            handler=_doc_read,
        ),
        ToolDefinition(
            name="doc_write",
            description="生成或覆盖办公文档（.docx/.xlsx/.pptx）。只在用户明确要求 Word、Excel 或 PPT 时使用；用户没有指定格式时写 Markdown（.md），不要默认生成 Office 文件。docx 传 Markdown 行文本，xlsx 传二维数组或表格行，pptx 传幻灯片数组或以 --- 分隔的 Markdown。",
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "工作区内的目标文件路径"},
                    "content": {
                        "description": "要写入的结构化内容（字符串或数组）",
                        "oneOf": [{"type": "string"}, {"type": "array"}],
                    },
                },
                "required": ["path", "content"],
            },
            risk_level="medium",
            handler=_doc_write,
        ),
    ]
