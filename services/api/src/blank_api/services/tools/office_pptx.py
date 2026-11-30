# -*- coding: utf-8 -*-
"""PPTX 生成模板（v6）。

模型写 PPT 最容易出的问题不是“没内容”，而是所有内容挤在页面顶部、字号忽大忽小、
一页里标题/正文/数据/结论没有层级。这里用一个统一的 16:9 版式把每页拆成：

    标题 → 副标题 → 主体（要点 / 数据卡 / 表格 / 原生图表）→ 底部总结 → 页脚

`doc_write` 的 pptx 分支调用本模块；模型只提供内容字段，不再自己拼位置。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

SLIDE_W = Inches(13.333)
SLIDE_H = Inches(7.5)
MARGIN_X = Inches(0.62)
CONTENT_W = SLIDE_W - MARGIN_X * 2
BODY_TOP = Inches(1.82)
FOOTER_Y = Inches(7.02)
SUMMARY_H = Inches(1.02)
SUMMARY_TOP = Inches(5.74)

INK = RGBColor(0x1E, 0x29, 0x3B)
MUTED = RGBColor(0x5B, 0x66, 0x78)
FAINT = RGBColor(0x8A, 0x94, 0xA3)
ACCENT = RGBColor(0xB4, 0x4A, 0x1F)
ACCENT_SOFT = RGBColor(0xFB, 0xF0, 0xE8)
CARD_BG = RGBColor(0xF8, 0xFA, 0xFC)
LINE = RGBColor(0xE2, 0xE8, 0xF0)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
FONT = "Microsoft YaHei"


def _slides(content: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if isinstance(content, list):
        raw = content
    elif isinstance(content, str):
        stripped = content.strip()
        raw = []
        if stripped.startswith("["):
            try:
                parsed = __import__("json").loads(stripped)
            except ValueError:
                parsed = None
            if isinstance(parsed, list):
                raw = parsed
        if not raw:
            for chunk in stripped.split("\n---\n"):
                lines = [line.strip() for line in chunk.splitlines() if line.strip()]
                if lines:
                    raw.append({"title": lines[0].lstrip("# ").strip(), "bullets": lines[1:]})
    else:
        raw = []
    for item in raw:
        if isinstance(item, dict):
            rows.append(item)
        elif str(item).strip():
            rows.append({"title": str(item).strip(), "bullets": []})
    return rows


def _font(run, size: float, *, bold: bool = False, color: RGBColor = INK) -> None:
    run.font.name = FONT
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = color


def _text(
    slide,
    x,
    y,
    w,
    h,
    text: str,
    size: float,
    *,
    bold: bool = False,
    color: RGBColor = INK,
    align=PP_ALIGN.LEFT,
    anchor=MSO_ANCHOR.TOP,
    line_spacing: float = 1.1,
):
    box = slide.shapes.add_textbox(x, y, w, h)
    frame = box.text_frame
    frame.clear()
    frame.word_wrap = True
    frame.margin_left = 0
    frame.margin_right = 0
    frame.margin_top = 0
    frame.margin_bottom = 0
    frame.vertical_anchor = anchor
    lines = str(text or "").split("\n")
    for index, line in enumerate(lines):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.alignment = align
        paragraph.line_spacing = line_spacing
        run = paragraph.add_run()
        run.text = line
        _font(run, size, bold=bold, color=color)
    return box


def _rect(slide, x, y, w, h, fill: RGBColor, *, line: RGBColor | None = None, radius: bool = True):
    shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if radius else MSO_SHAPE.RECTANGLE
    shape = slide.shapes.add_shape(shape_type, x, y, w, h)
    shape.fill.solid()
    shape.fill.fore_color.rgb = fill
    if line is None:
        shape.line.fill.background()
    else:
        shape.line.color.rgb = line
        shape.line.width = Pt(0.75)
    if radius:
        try:
            shape.adjustments[0] = 0.08
        except Exception:  # noqa: BLE001 - 个别模板不支持圆角参数
            pass
    return shape


def _text_in_shape(shape, paragraphs: list[tuple[str, float, bool, RGBColor]], *, margins=0.12):
    frame = shape.text_frame
    frame.clear()
    frame.word_wrap = True
    frame.margin_left = Inches(margins)
    frame.margin_right = Inches(margins)
    frame.margin_top = Inches(margins)
    frame.margin_bottom = Inches(margins)
    frame.vertical_anchor = MSO_ANCHOR.TOP
    for index, (text, size, bold, color) in enumerate(paragraphs):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.alignment = PP_ALIGN.LEFT
        paragraph.space_after = Pt(2)
        run = paragraph.add_run()
        run.text = text
        _font(run, size, bold=bold, color=color)


def _card_values(item: dict[str, Any]) -> tuple[str, str, str]:
    raw = item.get("card") if isinstance(item, dict) else None
    if raw is None:
        raw = item
    if isinstance(raw, dict):
        return (
            str(raw.get("value") or ""),
            str(raw.get("label") or ""),
            str(raw.get("note") or ""),
        )
    text = str(raw or "").strip()
    if "|" in text:
        value, label = text.split("|", 1)
        return value.strip(), label.strip(), ""
    if "：" in text:
        label, value = text.split("：", 1)
        return value.strip(), label.strip(), ""
    return text, "", ""


def _add_cards(slide, x, y, w, h, cards: list[Any]) -> None:
    values = [_card_values(item if isinstance(item, dict) else {"value": item}) for item in cards[:4]]
    if not values:
        return
    gap = Inches(0.16)
    card_w = int((w - gap * (len(values) - 1)) / len(values))
    for index, (value, label, note) in enumerate(values):
        left = x + index * (card_w + gap)
        shape = _rect(slide, left, y, card_w, h, CARD_BG, line=LINE)
        try:
            shape.shadow.inherit = False
        except Exception:  # noqa: BLE001 - 个别模板没有 shadow 节点
            pass
        _text_in_shape(
            shape,
            [
                (value or "—", 24, True, ACCENT),
                (label, 11.5, False, MUTED),
                (note, 10.5, False, FAINT),
            ],
        )


def _add_bullets(slide, x, y, w, h, bullets: list[Any], size: float = 17.5) -> None:
    rows = [str(item).strip() for item in bullets if str(item).strip()]
    if not rows:
        return
    columns = 2 if len(rows) > 6 and w > Inches(8) else 1
    per_column = (len(rows) + columns - 1) // columns
    gap = Inches(0.28)
    col_w = int((w - gap * (columns - 1)) / columns)
    for column in range(columns):
        chunk = rows[column * per_column : (column + 1) * per_column]
        if not chunk:
            continue
        box = slide.shapes.add_textbox(x + column * (col_w + gap), y, col_w, h)
        frame = box.text_frame
        frame.clear()
        frame.word_wrap = True
        frame.margin_left = 0
        frame.margin_right = 0
        frame.margin_top = 0
        frame.margin_bottom = 0
        frame.vertical_anchor = MSO_ANCHOR.MIDDLE
        for index, text in enumerate(chunk):
            paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
            paragraph.space_after = Pt(8)
            paragraph.line_spacing = 1.18
            run = paragraph.add_run()
            run.text = f"•  {text}"
            _font(run, size, color=INK)


def _add_table(slide, x, y, w, h, rows: list[list[Any]]) -> None:
    rows = [list(row) for row in rows if row][:8]
    if not rows:
        return
    cols = min(max(len(row) for row in rows), 6)
    rows = [row[:cols] + [""] * (cols - len(row[:cols])) for row in rows]
    header_h = Inches(0.42)
    if len(rows) > 1:
        body_h = max(Inches(0.22), min(Inches(0.38), int((h - header_h) / (len(rows) - 1))))
    else:
        body_h = Inches(0.38)
    total_h = int(header_h + body_h * (len(rows) - 1))
    top = y + max(0, int((h - total_h) / 2))
    table_shape = slide.shapes.add_table(len(rows), cols, x, top, w, total_h)
    table = table_shape.table
    col_w = int(w / cols)
    for index in range(cols):
        table.columns[index].width = col_w
    for row_index, row in enumerate(rows):
        table.rows[row_index].height = header_h if row_index == 0 else body_h
        for col_index, value in enumerate(row):
            cell = table.cell(row_index, col_index)
            cell.margin_left = Inches(0.08)
            cell.margin_right = Inches(0.08)
            cell.margin_top = Inches(0.04)
            cell.margin_bottom = Inches(0.04)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.fill.solid()
            if row_index == 0:
                cell.fill.fore_color.rgb = ACCENT
            elif row_index % 2 == 0:
                cell.fill.fore_color.rgb = CARD_BG
            else:
                cell.fill.fore_color.rgb = WHITE
            frame = cell.text_frame
            frame.clear()
            frame.word_wrap = True
            paragraph = frame.paragraphs[0]
            run = paragraph.add_run()
            run.text = str(value)
            _font(
                run,
                13 if row_index else 12.5,
                bold=row_index == 0,
                color=WHITE if row_index == 0 else INK,
            )


def _chart_type(value: str):
    name = str(value or "bar").lower()
    if name in ("line", "折线"):
        return XL_CHART_TYPE.LINE_MARKERS
    if name in ("pie", "饼"):
        return XL_CHART_TYPE.PIE
    if name in ("bar", "horizontal", "条形"):
        return XL_CHART_TYPE.BAR_CLUSTERED
    return XL_CHART_TYPE.COLUMN_CLUSTERED


def _add_chart(slide, x, y, w, h, chart: dict[str, Any]) -> None:
    if not isinstance(chart, dict):
        return
    categories = [str(item) for item in (chart.get("categories") or [])]
    series = chart.get("series") or []
    if not categories or not isinstance(series, list):
        return
    data = CategoryChartData()
    data.categories = categories
    added = 0
    for item in series[:4]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        try:
            values = [
                float(str(value).replace(",", "").replace("%", "").strip())
                for value in (item.get("values") or [])
            ]
        except (TypeError, ValueError):
            continue
        if len(values) >= len(categories):
            data.add_series(name, values[: len(categories)])
            added += 1
    if added == 0:
        return
    shape = slide.shapes.add_chart(_chart_type(str(chart.get("type") or "bar")), x, y, w, h, data)
    target = shape.chart
    target.has_title = False
    target.font.name = FONT
    target.font.size = Pt(11)
    palette = (ACCENT, RGBColor(0x2F, 0x5D, 0x8A), RGBColor(0xD9, 0x8A, 0x4E), RGBColor(0x4D, 0x7C, 0x5B))
    for index, item in enumerate(target.series):
        color = palette[index % len(palette)]
        try:
            item.format.fill.solid()
            item.format.fill.fore_color.rgb = color
        except Exception:  # noqa: BLE001 - 折线图没有 fill，改线色
            try:
                item.format.line.color.rgb = color
            except Exception:
                pass
    try:
        plot = target.plots[0]
        plot.has_data_labels = True
        plot.data_labels.font.size = Pt(10)
        plot.data_labels.font.name = FONT
    except Exception:  # noqa: BLE001 - 饼图/折线图个别版本没有 data_labels
        pass
    if len(series) > 1:
        target.has_legend = True
        target.legend.position = XL_LEGEND_POSITION.BOTTOM
        target.legend.include_in_layout = False
    else:
        target.has_legend = False


def _add_summary(slide, text: Any) -> None:
    content = "；".join(str(item) for item in text) if isinstance(text, list) else str(text or "")
    content = content.strip()
    if not content:
        return
    shape = _rect(slide, MARGIN_X, SUMMARY_TOP, CONTENT_W, SUMMARY_H, ACCENT_SOFT)
    try:
        shape.shadow.inherit = False
    except Exception:  # noqa: BLE001
        pass
    frame = shape.text_frame
    frame.clear()
    frame.word_wrap = True
    frame.margin_left = Inches(0.2)
    frame.margin_right = Inches(0.2)
    frame.margin_top = Inches(0.12)
    frame.margin_bottom = Inches(0.10)
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    label = frame.paragraphs[0]
    label.alignment = PP_ALIGN.LEFT
    run = label.add_run()
    run.text = "结论"
    _font(run, 10.5, bold=True, color=ACCENT)
    body = frame.add_paragraph()
    body.alignment = PP_ALIGN.LEFT
    body.space_before = Pt(3)
    run = body.add_run()
    run.text = content
    _font(run, 14.5, color=INK)


def _add_footer(slide, footer: str, page: int, total: int) -> None:
    line = _rect(slide, MARGIN_X, FOOTER_Y, CONTENT_W, Pt(0.75), LINE, line=None, radius=False)
    line.line.fill.background()
    _text(slide, MARGIN_X, FOOTER_Y + Inches(0.08), Inches(9.5), Inches(0.26), footer, 9, color=FAINT)
    _text(
        slide,
        SLIDE_W - MARGIN_X - Inches(1.2),
        FOOTER_Y + Inches(0.08),
        Inches(1.2),
        Inches(0.26),
        f"{page} / {total}",
        9,
        color=FAINT,
        align=PP_ALIGN.RIGHT,
    )


def _add_header(slide, title: str, subtitle: str) -> None:
    _rect(slide, MARGIN_X, Inches(0.48), Inches(0.07), Inches(0.62), ACCENT, line=None, radius=False)
    _text(
        slide,
        MARGIN_X + Inches(0.2),
        Inches(0.42),
        CONTENT_W - Inches(0.2),
        Inches(0.72),
        title or "未命名",
        25,
        bold=True,
    )
    if subtitle:
        _text(
            slide,
            MARGIN_X + Inches(0.2),
            Inches(1.16),
            CONTENT_W - Inches(0.2),
            Inches(0.34),
            subtitle,
            12.5,
            color=MUTED,
        )
    _rect(slide, MARGIN_X, Inches(1.62), CONTENT_W, Pt(0.75), LINE, line=None, radius=False)


def _cover_slide(prs, item: dict[str, Any], page: int, total: int) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    _rect(slide, Inches(0), Inches(0), SLIDE_W, Inches(0.12), ACCENT, line=None, radius=False)
    _text(slide, MARGIN_X, Inches(2.15), CONTENT_W, Inches(1.5), str(item.get("title") or ""), 36, bold=True)
    subtitle = str(item.get("subtitle") or item.get("summary") or "")
    if subtitle:
        _text(slide, MARGIN_X, Inches(3.72), CONTENT_W, Inches(0.8), subtitle, 16, color=MUTED)
    _rect(slide, MARGIN_X, Inches(4.72), Inches(1.4), Pt(2), ACCENT, line=None, radius=False)
    _add_footer(slide, str(item.get("footer") or ""), page, total)


def _content_slide(prs, item: dict[str, Any], page: int, total: int) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    _add_header(slide, str(item.get("title") or ""), str(item.get("subtitle") or ""))
    body_top = BODY_TOP
    body_bottom = SUMMARY_TOP - Inches(0.24) if item.get("summary") else FOOTER_Y - Inches(0.2)
    body_h = int(body_bottom - body_top)

    cards = item.get("cards") or []
    bullets = item.get("bullets") or []
    table = item.get("table") or []
    chart = item.get("chart") or {}
    if isinstance(cards, dict):
        cards = [cards]
    if not isinstance(cards, list):
        cards = []
    if isinstance(bullets, str):
        bullets = [bullets]
    if not isinstance(bullets, list):
        bullets = []
    if isinstance(table, dict):
        table = table.get("rows") or []
    if not isinstance(table, list):
        table = []
    if not isinstance(chart, dict):
        chart = {}
    if cards:
        card_h = Inches(1.08)
        _add_cards(slide, MARGIN_X, body_top, CONTENT_W, card_h, cards)
        body_top += card_h + Inches(0.2)
        body_h = int(body_bottom - body_top)

    visual = bool(table or chart)
    if bullets and visual:
        left_w = int(CONTENT_W * 0.46)
        right_x = MARGIN_X + left_w + Inches(0.28)
        right_w = CONTENT_W - left_w - Inches(0.28)
        _add_bullets(slide, MARGIN_X, body_top, left_w, body_h, bullets)
        chart_h = int(body_h * 0.58) if chart and table else body_h
        if chart:
            _add_chart(slide, right_x, body_top, right_w, chart_h, chart)
        if table:
            table_y = body_top + chart_h + Inches(0.14) if chart else body_top
            table_h = int(body_bottom - table_y)
            _add_table(slide, right_x, table_y, right_w, table_h, table if isinstance(table, list) else [])
    elif bullets:
        _add_bullets(slide, MARGIN_X, body_top, CONTENT_W, body_h, bullets)
    else:
        chart_h = int(body_h * 0.58) if chart and table else body_h
        if chart:
            _add_chart(slide, MARGIN_X, body_top, CONTENT_W, chart_h, chart)
        if table:
            table_y = body_top + chart_h + Inches(0.14) if chart else body_top
            table_h = int(body_bottom - table_y)
            _add_table(slide, MARGIN_X, table_y, CONTENT_W, table_h, table if isinstance(table, list) else [])

    _add_summary(slide, item.get("summary") or "")
    _add_footer(slide, str(item.get("footer") or ""), page, total)


def write_pptx(target: Path, content: Any) -> int:
    slides_data = _slides(content)
    if not slides_data:
        slides_data = [{"title": "空白演示文稿"}]
    prs = Presentation()
    prs.slide_width = SLIDE_W
    prs.slide_height = SLIDE_H
    total = len(slides_data)
    for index, item in enumerate(slides_data):
        page = index + 1
        cover = item.get("layout") == "cover" or (
            index == 0
            and not any(item.get(key) for key in ("bullets", "cards", "table", "chart", "summary"))
        )
        if cover:
            _cover_slide(prs, item, page, total)
        else:
            _content_slide(prs, item, page, total)
    prs.save(str(target))
    return total
