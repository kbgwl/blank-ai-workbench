"""v6 Phase A：产物预览契约。

锁住四件事：

1. 图片是原生渲染（浏览器原图），不是“文本预览”；
2. Office 在页面渲染器接入前只能是 ``structured_preview``，并且必须带
   ``layout_not_preserved`` 警告，不能伪装成原版式；
3. PDF/SVG/未知二进制返回 ``download_only``，给原文件下载入口；
4. 预览不修改原文件，sha256 与预览前一致。
"""
from __future__ import annotations

import hashlib

from blank_api.services.artifact_preview import (
    FIDELITY_EXACT,
    FIDELITY_LIMITED,
    MODE_DOWNLOAD_ONLY,
    MODE_NATIVE_RENDER,
    MODE_STRUCTURED_PREVIEW,
    build_preview_result,
    renderer_capabilities,
)
from blank_api.services.workspace import read_text_file


def _build(root, relative):
    data = read_text_file(root, relative)
    return build_preview_result(root, relative, data, download_url=f"/raw/{relative}")


def _warning_codes(built) -> set[str]:
    return {item.code for item in built.result.warnings}


def test_text_preview_is_structured_and_keeps_download(tmp_path):
    target = tmp_path / "notes.md"
    target.write_text("# 标题\n\n正文\n", encoding="utf-8")

    built = _build(tmp_path, "notes.md")

    assert built.result.mode == MODE_STRUCTURED_PREVIEW
    assert built.result.fidelity == FIDELITY_LIMITED
    assert built.result.content_format == "markdown"
    assert built.result.original_download_url.endswith("/notes.md")
    assert built.result.sha256 == hashlib.sha256(target.read_bytes()).hexdigest()


def test_image_is_native_render_with_exact_fidelity(tmp_path):
    target = tmp_path / "logo.png"
    target.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00binary")

    built = _build(tmp_path, "logo.png")

    assert built.result.mode == MODE_NATIVE_RENDER
    assert built.result.fidelity == FIDELITY_EXACT
    assert built.result.renderer == "browser-image"
    assert built.content == ""


def test_pdf_is_native_pdfjs_and_svg_stays_download_only(tmp_path):
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    with open(tmp_path / "deck.pdf", "wb") as handle:
        writer.write(handle)
    (tmp_path / "icon.svg").write_text("<svg><script>alert(1)</script></svg>", encoding="utf-8")

    pdf = _build(tmp_path, "deck.pdf")
    svg = _build(tmp_path, "icon.svg")

    assert pdf.result.mode == MODE_NATIVE_RENDER
    assert pdf.result.renderer == "pdfjs"
    assert pdf.result.document_url.endswith("/deck.pdf")
    assert len(pdf.result.pages) == 1
    assert svg.result.mode == MODE_DOWNLOAD_ONLY
    assert "svg_requires_sanitizing" in _warning_codes(svg)


def test_unknown_binary_is_download_only_not_fake_text(tmp_path):
    (tmp_path / "data.bin").write_bytes(b"\x00\x01\x02\x03")

    built = _build(tmp_path, "data.bin")

    assert built.result.mode == MODE_DOWNLOAD_ONLY
    assert "binary_preview_unavailable" in _warning_codes(built)
    assert built.content == ""


def test_docx_is_structured_preview_and_never_claims_original_layout(tmp_path):
    from docx import Document

    target = tmp_path / "report.docx"
    document = Document()
    document.add_heading("调研报告", level=1)
    document.add_paragraph("正文段落。")
    document.save(target)
    before = target.read_bytes()

    built = _build(tmp_path, "report.docx")

    assert built.result.mode == MODE_STRUCTURED_PREVIEW
    assert built.result.fidelity == FIDELITY_LIMITED
    assert built.result.renderer == "python-docx"
    assert built.result.content_format == "html"
    assert "layout_not_preserved" in _warning_codes(built)
    assert "调研报告" in built.content
    assert "<p" in built.html
    assert target.read_bytes() == before


def test_pptx_and_xlsx_are_structured_with_explicit_warnings(tmp_path):
    from openpyxl import Workbook
    from pptx import Presentation

    deck = tmp_path / "deck.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[0])
    slide.shapes.title.text = "年度汇报"
    presentation.save(deck)

    book = tmp_path / "book.xlsx"
    workbook = Workbook()
    workbook.active.append(["型号", "数量"])
    workbook.active.append(["LR10D", 3])
    workbook.save(book)

    ppt = _build(tmp_path, "deck.pptx")
    xlsx = _build(tmp_path, "book.xlsx")

    assert ppt.result.mode == MODE_STRUCTURED_PREVIEW
    assert ppt.result.renderer == "python-pptx"
    assert "layout_not_preserved" in _warning_codes(ppt)
    assert "年度汇报" in ppt.content

    assert xlsx.result.mode == MODE_STRUCTURED_PREVIEW
    assert xlsx.result.renderer == "openpyxl"
    assert "layout_not_preserved" in _warning_codes(xlsx)
    assert "LR10D" in xlsx.content


def test_empty_file_is_structured_with_empty_warning(tmp_path):
    (tmp_path / "empty.txt").write_text("", encoding="utf-8")

    built = _build(tmp_path, "empty.txt")

    assert built.result.mode == MODE_STRUCTURED_PREVIEW
    assert "empty_file" in _warning_codes(built)


def test_renderer_capabilities_do_not_pretend_missing_renderers_work():
    caps = {item.kind: item for item in renderer_capabilities()}
    assert caps["structured"].available is True
    assert caps["image"].available is True
    assert {"powerpoint_com", "word_com", "excel_com"} <= set(caps)
    # 环境相关：有对应 Office 应用就应报可用，没有就必须给出原因；不能两边都空。
    for kind, label in (("powerpoint_com", "PowerPoint"), ("word_com", "Word"), ("excel_com", "Excel")):
        if caps[kind].available:
            assert caps[kind].version
            assert label in caps[kind].reason
        else:
            assert caps[kind].reason
    # PDF.js 由前端 worker 提供；没有构建产物时必须说清。
    if not caps["pdfjs"].available:
        assert caps["pdfjs"].reason


async def _bind_project(client, workspace):
    created = await client.post("/api/v1/projects", json={"name": "preview", "description": "d"})
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    bound = await client.post(
        f"/api/v1/projects/{project_id}/workspaces",
        json={"path": str(workspace)},
    )
    assert bound.status_code == 201, bound.text
    return project_id


async def test_file_api_exposes_preview_contract_and_capabilities(client, workspace):
    from docx import Document

    target = workspace / "api-report.docx"
    document = Document()
    document.add_paragraph("接口预览正文")
    document.save(target)
    before = target.read_bytes()
    project_id = await _bind_project(client, workspace)

    response = await client.get(
        f"/api/v1/projects/{project_id}/file",
        params={"path": "api-report.docx"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    preview = body["preview_result"]
    assert preview["mode"] == MODE_STRUCTURED_PREVIEW
    assert preview["fidelity"] == FIDELITY_LIMITED
    assert preview["sha256"] == hashlib.sha256(before).hexdigest()
    assert preview["original_download_url"].endswith("api-report.docx")
    assert any(item["code"] == "layout_not_preserved" for item in preview["warnings"])
    assert "接口预览正文" in body["content"]
    assert body["html"]
    assert "版式未完全还原" in body["message"]

    image = await client.get(
        f"/api/v1/projects/{project_id}/file",
        params={"path": "logo.png"},
    )
    assert image.status_code == 200
    assert image.json()["preview_result"]["mode"] == MODE_NATIVE_RENDER

    capabilities = await client.get(f"/api/v1/projects/{project_id}/artifact-preview/capabilities")
    assert capabilities.status_code == 200
    kinds = {item["kind"] for item in capabilities.json()["renderers"]}
    assert {"structured", "image", "libreoffice", "powerpoint_com", "word_com", "excel_com", "pdfjs"} <= kinds
    assert target.read_bytes() == before
