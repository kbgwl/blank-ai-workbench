"""v6 Phase D：HTML 资源打包、ZIP 目录、旧格式/ODS 降级。"""
from __future__ import annotations

import zipfile

from blank_api.services.archive_preview import build_zip_manifest
from blank_api.services.artifact_preview import (
    MODE_DOWNLOAD_ONLY,
    MODE_STRUCTURED_PREVIEW,
    build_preview_result,
)
from blank_api.services.html_preview import build_html_bundle
from blank_api.services.workspace import read_text_file


def _preview(root, name):
    data = read_text_file(root, name)
    return build_preview_result(root, name, data, download_url=f"/raw/{name}")


def test_html_bundle_inlines_local_css_images_and_blocks_active_content(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "bg.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00fake")
    (root / "style.css").write_text("body { background: url(bg.png); }", encoding="utf-8")
    (root / "index.html").write_text(
        """<!doctype html><html><head>
        <link rel="stylesheet" href="style.css">
        <script>alert(1)</script>
        </head><body>
        <h1>Hello</h1>
        <img src="bg.png">
        <img src="https://evil.example/x.png">
        <img src="../secret.png">
        <iframe src="https://evil.example/frame"></iframe>
        </body></html>""",
        encoding="utf-8",
    )

    bundle, warnings = build_html_bundle(root, "index.html", (root / "index.html").read_text(encoding="utf-8"))

    assert "data:image/png;base64," in bundle
    assert "url('data:image/png;base64," in bundle
    assert "<script" not in bundle.lower()
    assert "<iframe" not in bundle.lower()
    assert "https://evil.example" not in bundle
    assert "../secret" not in bundle
    assert "default-src 'none'" in bundle
    codes = {code for code, _message in warnings}
    assert {"scripts_blocked", "external_resources_blocked", "unsafe_resource_path"} <= codes


def test_html_preview_contract_uses_bundled_html(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "img.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00fake")
    (root / "index.html").write_text("<html><body><img src='img.png'></body></html>", encoding="utf-8")

    built = _preview(root, "index.html")

    assert built.result.mode == MODE_STRUCTURED_PREVIEW
    assert built.result.renderer == "sandbox-html"
    assert "data:image/png;base64," in built.html
    assert built.summary == "HTML 页面"


def test_zip_manifest_lists_entries_without_extracting(tmp_path):
    target = tmp_path / "bundle.zip"
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("docs/readme.txt", "hello")
        archive.writestr("data/table.csv", "a,b\n1,2\n")

    manifest, warnings = build_zip_manifest(target)

    assert "docs/readme.txt" in manifest
    assert "data/table.csv" in manifest
    assert "未解压" in manifest
    assert warnings == []


def test_zip_manifest_flags_unsafe_paths(tmp_path):
    target = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("../evil.txt", "x")
        archive.writestr("ok.txt", "x")

    manifest, warnings = build_zip_manifest(target)

    assert "ok.txt" in manifest
    assert "evil.txt" in manifest
    assert any(code == "zip_unsafe_paths" for code, _message in warnings)


def test_zip_preview_is_a_structured_manifest_not_download_only(tmp_path):
    target = tmp_path / "bundle.zip"
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("a.txt", "x")

    built = _preview(tmp_path, "bundle.zip")

    assert built.result.mode == MODE_STRUCTURED_PREVIEW
    assert built.result.renderer == "zip-manifest"
    assert "a.txt" in built.content


async def test_file_api_returns_bundled_html(client, workspace):
    (workspace / "preview.html").write_text(
        "<html><head><script>alert(1)</script></head><body><img src='logo.png'></body></html>",
        encoding="utf-8",
    )
    created = await client.post("/api/v1/projects", json={"name": "p", "description": "d"})
    project_id = created.json()["id"]
    await client.post(
        f"/api/v1/projects/{project_id}/workspaces",
        json={"path": str(workspace)},
    )

    response = await client.get(
        f"/api/v1/projects/{project_id}/file",
        params={"path": "preview.html"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["preview_result"]["renderer"] == "sandbox-html"
    assert "data:image/png;base64," in body["html"]
    assert "<script" not in body["html"].lower()
    assert body["message"] == "HTML 页面"


def test_ods_and_legacy_office_have_explicit_fallbacks(tmp_path):
    (tmp_path / "sheet.ods").write_bytes(b"PK\x03\x04fake-ods")
    (tmp_path / "old.doc").write_bytes(b"\xd0\xcf\x11\xe0fake-doc")

    ods = _preview(tmp_path, "sheet.ods")
    legacy = _preview(tmp_path, "old.doc")

    assert ods.result.mode == MODE_DOWNLOAD_ONLY
    assert "libreoffice_renderer_unavailable" in {w.code for w in ods.result.warnings}
    assert legacy.result.mode == MODE_DOWNLOAD_ONLY
    assert "legacy_office_requires_render" in {w.code for w in legacy.result.warnings}
