"""v6 Phase B：PPTX → PDF 渲染链与缓存。

真实 PowerPoint COM 验证放在手工验收；这里锁住可重复的契约：

1. 渲染成功后是 converted_render / high，页数来自真实 PDF；
2. 同一文件第二次命中缓存，不再启动渲染器；
3. 缓存按项目隔离，preview_id 不能穿越目录；
4. 渲染器不可用时 /artifact-preview 退回结构化预览并给出原因。
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from blank_api.services import artifact_preview
from blank_api.services.artifact_preview import (
    FIDELITY_HIGH,
    MODE_CONVERTED_RENDER,
    build_powerpoint_visual_preview,
    load_cached_visual_preview,
    preview_cache_key,
    preview_document_path,
)
from blank_api.services.artifact_render import pdf_page_info


def _write_pdf(path: Path, pages: int = 3) -> None:
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=960, height=540)
    with open(path, "wb") as handle:
        writer.write(handle)


def test_pdf_page_info_returns_page_count_and_pt_size(tmp_path):
    target = tmp_path / "deck.pdf"
    _write_pdf(target, pages=14)

    rows = pdf_page_info(target)

    assert len(rows) == 14
    assert rows[0] == (0, 960.0, 540.0)


def test_powerpoint_visual_preview_caches_by_project_and_sha(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    workspace = tmp_path / "ws"
    workspace.mkdir()
    source = workspace / "deck.pptx"
    source.write_bytes(b"fake-pptx")
    sha = hashlib.sha256(source.read_bytes()).hexdigest()

    calls = {"n": 0}

    def fake_render(source_path, output_path, **_kwargs):
        calls["n"] += 1
        _write_pdf(output_path, pages=14)

    monkeypatch.setattr(artifact_preview, "_cache_root", lambda: cache)
    monkeypatch.setattr(artifact_preview, "render_powerpoint_to_pdf", fake_render)

    first = build_powerpoint_visual_preview(
        workspace,
        "deck.pptx",
        "project-a",
        sha=sha,
        download_url="/raw/deck.pptx",
    )

    assert first.mode == MODE_CONVERTED_RENDER
    assert first.fidelity == FIDELITY_HIGH
    assert first.renderer == "powerpoint_com"
    assert len(first.pages) == 14
    assert first.pages[0].width == 960.0
    assert "converted_render_limits" in {item.code for item in first.warnings}
    assert first.document_url.endswith("/document.pdf")
    assert calls["n"] == 1

    preview_id = preview_cache_key("project-a", sha)
    assert load_cached_visual_preview("project-a", preview_id) is not None
    assert load_cached_visual_preview("project-b", preview_id) is None
    assert preview_document_path("project-b", preview_id) is None
    assert preview_document_path("project-a", preview_id) is not None

    # 第二次必须命中缓存；渲染器一旦再被调用就让测试失败。
    def boom(*_args, **_kwargs):
        raise AssertionError("cache miss")

    monkeypatch.setattr(artifact_preview, "render_powerpoint_to_pdf", boom)
    second = build_powerpoint_visual_preview(
        workspace,
        "deck.pptx",
        "project-a",
        sha=sha,
        download_url="/raw/deck.pptx",
    )
    assert second.document_url == first.document_url
    assert calls["n"] == 1


def test_preview_document_path_rejects_traversal_and_bad_ids(tmp_path, monkeypatch):
    monkeypatch.setattr(artifact_preview, "_cache_root", lambda: tmp_path / "cache")
    assert preview_document_path("p", "../meta.json") is None
    assert preview_document_path("p", "x" * 40) is None


async def test_artifact_preview_falls_back_when_powerpoint_is_unavailable(
    client, workspace, monkeypatch
):
    from pptx import Presentation

    deck = workspace / "fallback.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[0])
    slide.shapes.title.text = "fallback"
    presentation.save(deck)

    created = await client.post("/api/v1/projects", json={"name": "p", "description": "d"})
    project_id = created.json()["id"]
    await client.post(
        f"/api/v1/projects/{project_id}/workspaces",
        json={"path": str(workspace)},
    )
    monkeypatch.setattr(
        "blank_api.services.artifact_render.office_powerpoint_status",
        lambda: (False, "测试环境没有 PowerPoint"),
    )

    response = await client.get(
        f"/api/v1/projects/{project_id}/artifact-preview",
        params={"path": "fallback.pptx"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "structured_preview"
    assert any(item["code"] == "office_render_unavailable" for item in body["warnings"])
    assert body["original_download_url"].endswith("fallback.pptx")
