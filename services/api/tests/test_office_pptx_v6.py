"""v6 PPT 生成模板：统一标题/主体/数据卡/总结/页脚层级。"""
from __future__ import annotations

from pptx import Presentation
from pptx.util import Inches, Pt

from blank_api.services.tools.office_pptx import write_pptx


def _deck(tmp_path):
    target = tmp_path / "deck-v6.pptx"
    content = [
        {"layout": "cover", "title": "北邮国昊调研报告", "subtitle": "公开信息与经营数据核验", "footer": "内部资料"},
        {
            "title": "经营规模与结构",
            "subtitle": "2025 年公开数据",
            "bullets": ["园区入驻企业 19 家", "运营面积 1.14 万㎡", "营收 1.65 亿元"],
            "cards": [
                {"value": "1.65 亿元", "label": "营收", "note": "同比 +12%"},
                {"value": "19 家", "label": "入驻企业", "note": "园区口径"},
                {"value": "20%", "label": "研发投入占比", "note": "估算"},
            ],
            "summary": "规模稳定，收入结构仍以园区运营为主。",
            "footer": "来源：公开年报",
        },
        {
            "title": "关键指标",
            "table": [["指标", "2024", "2025"], ["营收", "1.47 亿", "1.65 亿"], ["入驻企业", "17", "19"]],
            "summary": ["营收增长 12%", "入驻企业净增 2 家"],
        },
        {
            "title": "收入结构",
            "chart": {
                "type": "bar",
                "categories": ["园区运营", "企业服务", "其他"],
                "series": [{"name": "2025", "values": [62, 28, 10]}],
            },
        },
    ]
    assert write_pptx(target, content) == 4
    return target


def test_pptx_template_is_16_9_and_has_unified_hierarchy(tmp_path):
    target = _deck(tmp_path)
    prs = Presentation(str(target))

    assert len(prs.slides) == 4
    assert abs(float(prs.slide_width) / float(prs.slide_height) - 16 / 9) < 0.01

    texts = "\n".join(
        shape.text_frame.text
        for slide in prs.slides
        for shape in slide.shapes
        if getattr(shape, "has_text_frame", False)
    )
    for expected in (
        "北邮国昊调研报告",
        "经营规模与结构",
        "1.65 亿元",
        "规模稳定",
        "来源：公开年报",
        "营收增长 12%",
        "2 / 4",
    ):
        assert expected in texts, expected

    assert any(shape.has_table for slide in prs.slides for shape in slide.shapes)
    assert any(shape.has_chart for slide in prs.slides for shape in slide.shapes)


def test_pptx_template_keeps_text_readable_and_inside_the_slide(tmp_path):
    target = _deck(tmp_path)
    prs = Presentation(str(target))
    slide_w = int(prs.slide_width)
    slide_h = int(prs.slide_height)

    for slide in prs.slides:
        for shape in slide.shapes:
            left = int(shape.left or 0)
            top = int(shape.top or 0)
            width = int(shape.width or 0)
            height = int(shape.height or 0)
            assert left >= -Inches(0.02)
            assert top >= -Inches(0.02)
            assert left + width <= slide_w + Inches(0.02)
            assert top + height <= slide_h + Inches(0.02)

    sizes = [
        float(run.font.size.pt)
        for slide in prs.slides
        for shape in slide.shapes
        if getattr(shape, "has_text_frame", False)
        for paragraph in shape.text_frame.paragraphs
        for run in paragraph.runs
        if run.font.size is not None and run.text.strip()
    ]
    # 标题、正文、卡片值都必须明显大于旧模板的默认 18pt/小字；页脚 9pt 例外。
    assert max(sizes) >= 24
    assert any(12 <= size <= 20 for size in sizes)


def test_pptx_template_survives_missing_or_bad_chart_data(tmp_path):
    target = tmp_path / "bad.pptx"
    content = [
        {
            "title": "数据",
            "chart": {"type": "pie", "categories": ["A"], "series": [{"name": "x", "values": ["—"]}]},
            "bullets": "单条要点也可以传字符串",
        }
    ]
    assert write_pptx(target, content) == 1
    assert target.exists()
    assert Presentation(str(target)).slides
