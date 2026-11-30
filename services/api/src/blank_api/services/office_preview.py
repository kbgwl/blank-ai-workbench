# -*- coding: utf-8 -*-
"""Office 产物预览：把 docx / xlsx / pptx 抽成 markdown 文本给结果面板看。

真实痛点：任务会生成 Word/Excel/PPT，但文件面板只认文本，点开就是一句
「二进制文件，无法在结果区预览」——产物做出来了却看不见，等于没交付。

这里只做**文本层预览**：标题、段落、表格、工作表、幻灯片文字。公式、图表、
样式不还原——那需要一整套渲染器，不是这一层的职责。抽取有硬上限，坏文件/
超大文件都只返回已经拿到的那一段，绝不让预览接口把后端拖垮。
"""
from __future__ import annotations

import html
from pathlib import Path

MAX_CHARS = 20_000
MAX_TABLE_ROWS = 30
MAX_TABLE_COLS = 12
MAX_SHEETS = 3
MAX_SLIDES = 40
MAX_DOC_PARAGRAPHS = 2_000

OFFICE_SUFFIXES = frozenset({".docx", ".xlsx", ".pptx"})


def is_office(path: str) -> bool:
    return Path(str(path or "")).suffix.lower() in OFFICE_SUFFIXES


def _clip(parts: list[str]) -> tuple[str, bool]:
    text = "\n\n".join(part for part in parts if part.strip())
    if len(text) <= MAX_CHARS:
        return text, False
    return text[:MAX_CHARS] + "\n\n…（预览已截断）", True


def _cell(value: object) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ").strip()


def _table(rows: list[list[object]]) -> str:
    if not rows:
        return ""
    header = rows[0]
    body = rows[1:]
    width = max(len(row) for row in rows)
    header = header + [""] * (width - len(header))
    columns = min(width, MAX_TABLE_COLS)
    lines = [
        "| " + " | ".join(_cell(item) for item in header[:columns]) + " |",
        "| " + " | ".join(["---"] * columns) + " |",
    ]
    for row in body[:MAX_TABLE_ROWS]:
        cells = list(row) + [""] * (width - len(row))
        lines.append("| " + " | ".join(_cell(item) for item in cells[:columns]) + " |")
    # 真实的 Markdown 表格：预览层会渲染成 HTML 表格，和 Word 里的行列结构一致。
    return "\n".join(lines)


def _docx(path: Path) -> tuple[list[str], str]:
    from docx import Document

    document = Document(str(path))
    parts: list[str] = []
    paragraphs = 0
    for paragraph in document.paragraphs[:MAX_DOC_PARAGRAPHS]:
        text = (paragraph.text or "").strip()
        if not text:
            continue
        paragraphs += 1
        style = ""
        try:
            style = (paragraph.style.name or "").lower() if paragraph.style is not None else ""
        except Exception:  # noqa: BLE001 - 个别文档的样式对象读不出来
            style = ""
        if style.startswith("heading") or style.startswith("标题"):
            level = "".join(ch for ch in style if ch.isdigit())
            try:
                hashes = "#" * min(max(int(level or "1"), 1), 6)
            except ValueError:
                hashes = "#"
            parts.append(f"{hashes} {text}")
        elif style.startswith("list") or style.startswith("列表"):
            parts.append(f"- {text}")
        else:
            parts.append(text)
    for index, table in enumerate(document.tables[:10]):
        rows = []
        for row in table.rows[: MAX_TABLE_ROWS + 1]:
            rows.append([cell.text for cell in row.cells[:MAX_TABLE_COLS]])
        rendered = _table(rows)
        if rendered:
            parts.append(f"### 表格 {index + 1}\n\n{rendered}")
    summary = f"Word 文档 · {paragraphs} 段 · {len(document.tables)} 个表格"
    return parts, summary


def _xlsx(path: Path) -> tuple[list[str], str]:
    from openpyxl import load_workbook

    workbook = load_workbook(str(path), read_only=True, data_only=True)
    parts: list[str] = []
    try:
        sheets = list(workbook.worksheets)[:MAX_SHEETS]
        for sheet in sheets:
            rows = []
            for row in sheet.iter_rows(
                min_row=1, max_row=MAX_TABLE_ROWS + 1, max_col=MAX_TABLE_COLS, values_only=True
            ):
                rows.append(list(row))
            rendered = _table(rows)
            parts.append(f"## 工作表：{sheet.title}\n\n{rendered or '（空表）'}")
        summary = f"Excel 工作簿 · {len(workbook.worksheets)} 个工作表 · 预览前 {len(sheets)} 个"
    finally:
        workbook.close()
    return parts, summary


def _pptx(path: Path) -> tuple[list[str], str]:
    from pptx import Presentation

    presentation = Presentation(str(path))
    parts: list[str] = []
    count = 0
    for index, slide in enumerate(presentation.slides):
        if index >= MAX_SLIDES:
            break
        count += 1
        title = ""
        try:
            if slide.shapes.title is not None:
                title = (slide.shapes.title.text or "").strip()
        except Exception:  # noqa: BLE001 - 占位符缺失的幻灯片
            title = ""
        parts.append(f"## 第 {index + 1} 页" + (f"：{title}" if title else ""))
        for shape in slide.shapes:
            if not getattr(shape, "has_text_frame", False):
                continue
            for paragraph in shape.text_frame.paragraphs:
                text = (paragraph.text or "").strip()
                if text and text != title:
                    indent = "  " * min(int(getattr(paragraph, "level", 0) or 0), 4)
                    parts.append(f"{indent}- {text}")
    summary = f"PPT 演示文稿 · {len(presentation.slides)} 页 · 预览前 {count} 页"
    return parts, summary


def _pt(value) -> float | None:
    try:
        return float(value.pt)
    except (AttributeError, TypeError, ValueError):
        return None


def _run_html(run) -> str:
    """把一个 run 还原成行内 HTML：字体、字号、粗斜体、下划线、颜色。"""
    text = html.escape(str(run.text or "").replace("\t", " " * 4)).replace("\n", "<br/>")
    if not text:
        return ""
    styles: list[str] = []
    size = _pt(run.font.size)
    if size:
        styles.append(f"font-size:{size:g}pt")
    name = ""
    try:
        rpr = run._element.rPr
        if rpr is not None and rpr.rFonts is not None:
            from docx.oxml.ns import qn

            name = str(rpr.rFonts.get(qn("w:eastAsia")) or "")
    except Exception:  # noqa: BLE001 - 个别 run 的字体节点坏了就退回默认字体
        name = ""
    name = name or str(run.font.name or "")
    if name:
        styles.append(f"font-family:'{html.escape(name, quote=True)}'")
    if run.bold:
        styles.append("font-weight:700")
    if run.italic:
        styles.append("font-style:italic")
    if run.underline:
        styles.append("text-decoration:underline")
    try:
        color = run.font.color.rgb
        if color is not None:
            styles.append(f"color:#{color}")
    except Exception:  # noqa: BLE001 - theme 颜色取不到就按正文颜色
        pass
    return f'<span style="{";".join(styles)}">{text}</span>' if styles else text


def _paragraph_html(paragraph) -> str:
    """段落级样式：对齐、首行缩进、左右缩进、段前后距、行距。"""
    styles: list[str] = ["margin:0"]
    align = {0: "left", 1: "center", 2: "right", 3: "justify", 4: "justify"}.get(
        paragraph.alignment, ""
    )
    if align and align != "left":
        styles.append(f"text-align:{align}")
    fmt = paragraph.paragraph_format
    first = _pt(fmt.first_line_indent)
    if first:
        styles.append(f"text-indent:{first:g}pt")
    left = _pt(fmt.left_indent)
    if left:
        styles.append(f"margin-left:{left:g}pt")
    before = _pt(fmt.space_before)
    if before:
        styles.append(f"margin-top:{before:g}pt")
    after = _pt(fmt.space_after)
    if after:
        styles.append(f"margin-bottom:{after:g}pt")
    spacing = fmt.line_spacing
    if isinstance(spacing, (int, float)):
        styles.append(f"line-height:{float(spacing):g}")
    else:
        line_pt = _pt(spacing)
        if line_pt:
            styles.append(f"line-height:{line_pt:g}pt")
    inner = "".join(_run_html(run) for run in paragraph.runs)
    if not inner:
        if not str(paragraph.text or "").strip():
            # Word 里的空段落是排版的一部分（标题前的留白），别丢掉。
            return f'<p style="{";".join(styles)}">&nbsp;</p>'
        inner = html.escape(str(paragraph.text))
    return f'<p style="{";".join(styles)}">{inner}</p>'


def _cell_html(cell) -> str:
    parts: list[str] = []
    for paragraph in cell.paragraphs:
        parts.append(_paragraph_html(paragraph))
    body = "".join(parts) or "&nbsp;"
    span = 1
    try:
        span = int(cell._tc.grid_span or 1)
    except Exception:  # noqa: BLE001
        span = 1
    colspan = f' colspan="{span}"' if span > 1 else ""
    return f"<td{colspan}>{body}</td>"


def _table_html(table) -> str:
    rows: list[str] = []
    for row in table.rows:
        cells: list[str] = []
        seen: set[int] = set()
        for cell in row.cells:
            marker = id(cell._tc)
            if marker in seen:
                continue
            seen.add(marker)
            cells.append(_cell_html(cell))
        rows.append("<tr>" + "".join(cells) + "</tr>")
    align = {1: "margin-left:auto;margin-right:auto"}.get(table.alignment, "width:100%")
    return f'<table style="border-collapse:collapse;{align}">' + "".join(rows) + "</table>"


def extract_docx_html(path: Path | str) -> str:
    """把 docx 还原成接近 Word 的 HTML（字号、字体、对齐、缩进、表格）。

    只给预览用：不执行脚本、不加载外部资源；图片暂不内嵌，避免一次预览把
    整个 base64 图片库塞进响应。
    """
    from docx import Document
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(str(path))
    section = document.sections[0] if document.sections else None
    page_w = _pt(section.page_width) if section else None
    page_h = _pt(section.page_height) if section else None
    margin = {
        "top": _pt(section.top_margin) if section else None,
        "right": _pt(section.right_margin) if section else None,
        "bottom": _pt(section.bottom_margin) if section else None,
        "left": _pt(section.left_margin) if section else None,
    }
    width = page_w or 595.3
    height = page_h or 841.9
    margins = {key: (value if value is not None else 72) for key, value in margin.items()}
    content_w = max(100.0, width - margins["left"] - margins["right"])
    content_h = max(100.0, height - margins["top"] - margins["bottom"])
    base_size = 10.5
    base_font = "SimSun"
    try:
        normal = document.styles["Normal"]
        base_size = _pt(normal.font.size) or base_size
        base_font = str(normal.font.name or base_font)
    except Exception:  # noqa: BLE001
        pass

    body: list[str] = []
    for child in document.element.body.iterchildren():
        if isinstance(child, CT_P):
            body.append(_paragraph_html(Paragraph(child, document)))
        elif isinstance(child, CT_Tbl):
            body.append(_table_html(Table(child, document)))
    page_css = (
        f"width:{content_w:g}pt;min-height:{content_h:g}pt;"
        f"padding:{margins['top']:g}pt {margins['right']:g}pt "
        f"{margins['bottom']:g}pt {margins['left']:g}pt;"
    )
    return (
        "<!doctype html><html><head><meta charset=\"utf-8\"><style>"
        "html,body{margin:0;background:#eef0f3;}"
        ".docx-page{box-sizing:border-box;background:#fff;color:#111;"
        f"font-family:'{html.escape(base_font, quote=True)}';font-size:{base_size:g}pt;"
        "line-height:1.5;margin:12px auto;box-shadow:0 1px 6px rgba(0,0,0,.14);"
        f"{page_css}"
        "}"
        ".docx-page p{white-space:pre-wrap;word-break:break-word;}"
        ".docx-page table{width:100%;margin:4pt 0;}"
        ".docx-page td{border:0.75pt solid #444;padding:3pt 4pt;vertical-align:top;}"
        "</style></head><body><div class=\"docx-page\">"
        + "".join(body)
        + "</div></body></html>"
    )


_EXTRACTORS = {".docx": _docx, ".xlsx": _xlsx, ".pptx": _pptx}


def extract_structured_preview(path: Path | str) -> dict:
    """抽取 Office 文件的结构化内容预览。返回空 text 表示这份文件抽不出来。

    v6 起这个名字才是准确口径：它产出的是段落/表格/工作表/幻灯片文字，不是
    原版式渲染。调用方必须把它标成 ``structured_preview``，不能声称“按原文档
    版式预览”；页面渲染由 ``artifact_preview`` 的渲染器链负责。
    """
    target = Path(path)
    extractor = _EXTRACTORS.get(target.suffix.lower())
    if extractor is None:
        return {"text": "", "truncated": False, "summary": ""}
    try:
        parts, summary = extractor(target)
    except Exception:  # noqa: BLE001 - 坏文件/加密文件一律降级成"看不了"
        return {"text": "", "truncated": False, "summary": ""}
    text, truncated = _clip(parts)
    return {"text": text, "truncated": truncated, "summary": summary}


# 旧名保留给现有调用方；新代码请用 extract_structured_preview。
extract_office = extract_structured_preview
