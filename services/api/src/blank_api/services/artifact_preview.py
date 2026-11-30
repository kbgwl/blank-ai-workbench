# -*- coding: utf-8 -*-
"""产物预览的数据契约与能力探测（v6 Phase A）。

这个模块只回答两件事：

1. 这份文件**现在**能用哪种方式预览（原生渲染 / 转换渲染 / 结构化内容 / 仅下载）；
2. 预览结果的保真度、渲染器、警告和原文件下载入口。

真正的页面渲染（LibreOffice/Office COM → PDF → PDF.js）在 Phase B/C 接入。
在渲染器可用之前，Office 只能返回 ``structured_preview``，并且必须在
``warnings`` 里说清“版式未还原”——不能把文本抽取伪装成原版式预览。
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import shutil
import time
from dataclasses import asdict, dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from blank_api.config import get_settings
from blank_api.services.artifact_render import (
    RENDERER_POWERPOINT,
    RENDERER_VERSION,
    RenderFailure,
    new_temp_pdf,
    office_excel_status,
    office_powerpoint_status,
    office_word_status,
    pdf_page_info,
    render_office_to_pdf,
    render_powerpoint_to_pdf,
)
from blank_api.services.workspace import resolve_inside

MODE_NATIVE_RENDER = "native_render"
MODE_CONVERTED_RENDER = "converted_render"
MODE_STRUCTURED_PREVIEW = "structured_preview"
MODE_DOWNLOAD_ONLY = "download_only"
PREVIEW_MODES = (
    MODE_NATIVE_RENDER,
    MODE_CONVERTED_RENDER,
    MODE_STRUCTURED_PREVIEW,
    MODE_DOWNLOAD_ONLY,
)

FIDELITY_EXACT = "exact"
FIDELITY_HIGH = "high"
FIDELITY_LIMITED = "limited"
FIDELITIES = (FIDELITY_EXACT, FIDELITY_HIGH, FIDELITY_LIMITED)

CACHE_VERSION = "v1"
CACHE_TTL_SECONDS = 7 * 24 * 60 * 60
CACHE_MAX_ENTRIES = 64
_PREVIEW_ID = re.compile(r"^[0-9a-f]{40}$")

# SVG 是活动内容：未清洗前不能当图片内联，也不能交给浏览器直接执行脚本。
_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".avif"})
_MARKDOWN_SUFFIXES = frozenset({".md", ".markdown"})
_HTML_SUFFIXES = frozenset({".html", ".htm", ".xhtml"})
_JSON_SUFFIXES = frozenset({".json"})
_CSV_SUFFIXES = frozenset({".csv", ".tsv"})

_OFFICE_RENDERERS = {
    ".docx": "python-docx",
    ".xlsx": "openpyxl",
    ".pptx": "python-pptx",
}
_OFFICE_WARNINGS = {
    ".docx": (
        "layout_not_preserved",
        "当前是 Word 内容预览（段落/表格）；页眉页脚、图片、分页、字体回退与真实版式尚未还原。",
    ),
    ".xlsx": (
        "layout_not_preserved",
        "当前是 Excel 工作表文本预览；合并单元格、公式结果、条件格式、图表与打印区域尚未还原。",
    ),
    ".pptx": (
        "layout_not_preserved",
        "当前是 PPT 幻灯片文字预览；主题、母版、背景、图片裁剪、图表、动画与真实版式尚未还原。",
    ),
}


@dataclass(frozen=True)
class PreviewWarning:
    code: str
    message: str


def _converted_limits(renderer: str) -> PreviewWarning:
    label = {
        "powerpoint_com": "PowerPoint",
        "word_com": "Word",
        "excel_com": "Excel",
    }.get(renderer, "Office")
    return PreviewWarning(
        "converted_render_limits",
        f"由 {label} COM 转换为 PDF；分页、字体与嵌入对象可能与原应用有细微差异，"
        "宏、外链与交互不会保留。",
    )


@dataclass(frozen=True)
class PreviewPage:
    index: int
    width: float
    height: float
    asset_url: str = ""
    thumbnail_url: str = ""


@dataclass(frozen=True)
class PreviewResult:
    file_name: str
    mime: str
    size: int
    sha256: str
    mode: str
    renderer: str
    renderer_version: str
    fidelity: str
    original_download_url: str
    # 转换渲染的 PDF 文档 URL；结构化为空。
    document_url: str = ""
    pages: tuple[PreviewPage, ...] = field(default_factory=tuple)
    warnings: tuple[PreviewWarning, ...] = field(default_factory=tuple)
    # structured_preview 时后端已经抽出的内容格式；页面渲染模式为空。
    content_format: str = ""

    def to_dict(self) -> dict:
        data = asdict(self)
        data["pages"] = [dict(page) for page in data["pages"]]
        data["warnings"] = [dict(warning) for warning in data["warnings"]]
        return data


@dataclass(frozen=True)
class RendererCapability:
    kind: str
    available: bool
    version: str
    reason: str


@dataclass(frozen=True)
class BuiltPreview:
    """预览结果 + 现有 /file 接口仍要返回的兼容字段。"""

    result: PreviewResult
    content: str = ""
    html: str = ""
    truncated: bool = False
    summary: str = ""
    legacy_preview: str = ""


def file_sha256(path: Path | str, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _mime(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def _make_result(
    *,
    target: Path,
    stat,
    sha: str,
    download_url: str,
    mode: str,
    renderer: str,
    renderer_version: str,
    fidelity: str,
    warnings: tuple[PreviewWarning, ...] = (),
    pages: tuple[PreviewPage, ...] = (),
    content_format: str = "",
    document_url: str = "",
) -> PreviewResult:
    return PreviewResult(
        file_name=target.name,
        mime=_mime(target.name),
        size=int(stat.st_size),
        sha256=sha,
        mode=mode,
        renderer=renderer,
        renderer_version=renderer_version,
        fidelity=fidelity,
        original_download_url=download_url,
        document_url=document_url,
        pages=pages,
        warnings=warnings,
        content_format=content_format,
    )


def _text_format(suffix: str) -> str:
    if suffix in _MARKDOWN_SUFFIXES:
        return "markdown"
    if suffix in _HTML_SUFFIXES:
        return "html"
    if suffix in _JSON_SUFFIXES:
        return "json"
    if suffix in _CSV_SUFFIXES:
        return "csv"
    return "text"


def build_preview_result(
    root: Path | str,
    relative: str,
    data: dict,
    *,
    download_url: str,
) -> BuiltPreview:
    """为一枚工作区文件生成预览契约。

    ``data`` 是 ``read_text_file`` 的结果；文本内容直接复用，Office 才重新抽取。
    所有异常都在这里收口成 ``download_only``，绝不让预览失败拖垮 /file。
    """
    target = resolve_inside(root, relative)
    stat = target.stat()
    sha = file_sha256(target)
    suffix = target.suffix.lower()

    if stat.st_size == 0:
        result = _make_result(
            target=target,
            stat=stat,
            sha=sha,
            download_url=download_url,
            mode=MODE_STRUCTURED_PREVIEW,
            renderer="text",
            renderer_version="",
            fidelity=FIDELITY_LIMITED,
            warnings=(PreviewWarning("empty_file", "文件是空的，没有可预览的内容。"),),
            content_format="text",
        )
        return BuiltPreview(result=result)

    if suffix in _IMAGE_SUFFIXES:
        result = _make_result(
            target=target,
            stat=stat,
            sha=sha,
            download_url=download_url,
            mode=MODE_NATIVE_RENDER,
            renderer="browser-image",
            renderer_version="",
            fidelity=FIDELITY_EXACT,
        )
        return BuiltPreview(result=result)

    if suffix == ".svg":
        result = _make_result(
            target=target,
            stat=stat,
            sha=sha,
            download_url=download_url,
            mode=MODE_DOWNLOAD_ONLY,
            renderer="",
            renderer_version="",
            fidelity=FIDELITY_LIMITED,
            warnings=(
                PreviewWarning(
                    "svg_requires_sanitizing",
                    "SVG 可能包含脚本或外部引用，当前不内联预览；请下载后用可信工具打开。",
                ),
            ),
        )
        return BuiltPreview(result=result)

    if suffix == ".pdf":
        # PDF 是原始页面：直接交给前端 PDF.js 渲染，不需要后端转换。
        try:
            raw_pages = pdf_page_info(target)
            pages = tuple(
                PreviewPage(index=index, width=width, height=height)
                for index, width, height in raw_pages
            )
            warning_rows: tuple[PreviewWarning, ...] = ()
        except Exception:  # noqa: BLE001 - 页数解析失败不挡住 PDF.js 打开
            pages = ()
            warning_rows = (
                PreviewWarning(
                    "pdf_metadata_unavailable",
                    "PDF 页数/尺寸读取失败；仍可交给 PDF.js 打开，页面信息以渲染结果为准。",
                ),
            )
        result = _make_result(
            target=target,
            stat=stat,
            sha=sha,
            download_url=download_url,
            mode=MODE_NATIVE_RENDER,
            renderer="pdfjs",
            renderer_version="frontend",
            fidelity=FIDELITY_EXACT,
            warnings=warning_rows,
            pages=pages,
            document_url=download_url,
        )
        return BuiltPreview(result=result)

    if suffix in _OFFICE_RENDERERS:
        return _office_preview(target, stat, sha, download_url, suffix)

    if suffix == ".zip":
        from blank_api.services.archive_preview import build_zip_manifest

        manifest, issues = build_zip_manifest(target)
        warnings = tuple(PreviewWarning(code, message) for code, message in issues)
        if manifest:
            result = _make_result(
                target=target,
                stat=stat,
                sha=sha,
                download_url=download_url,
                mode=MODE_STRUCTURED_PREVIEW,
                renderer="zip-manifest",
                renderer_version="",
                fidelity=FIDELITY_LIMITED,
                warnings=warnings,
                content_format="markdown",
            )
            return BuiltPreview(result=result, content=manifest, summary="ZIP 压缩包")
        result = _make_result(
            target=target,
            stat=stat,
            sha=sha,
            download_url=download_url,
            mode=MODE_DOWNLOAD_ONLY,
            renderer="",
            renderer_version="",
            fidelity=FIDELITY_LIMITED,
            warnings=warnings
            or (PreviewWarning("zip_unavailable", "压缩包无法读取；请下载原文件查看。"),),
        )
        return BuiltPreview(result=result)

    if suffix in {".ods", ".odt", ".odp"}:
        result = _make_result(
            target=target,
            stat=stat,
            sha=sha,
            download_url=download_url,
            mode=MODE_DOWNLOAD_ONLY,
            renderer="",
            renderer_version="",
            fidelity=FIDELITY_LIMITED,
            warnings=(
                PreviewWarning(
                    "libreoffice_renderer_unavailable",
                    "ODS/ODT/ODP 需要 LibreOffice 渲染；当前未接入，请下载原文件或用 Office 另存为 DOCX/XLSX/PPTX。",
                ),
            ),
        )
        return BuiltPreview(result=result)

    if suffix in {".doc", ".xls", ".ppt"}:
        result = _make_result(
            target=target,
            stat=stat,
            sha=sha,
            download_url=download_url,
            mode=MODE_DOWNLOAD_ONLY,
            renderer="",
            renderer_version="",
            fidelity=FIDELITY_LIMITED,
            warnings=(
                PreviewWarning(
                    "legacy_office_requires_render",
                    "旧版 Office 格式由对应 Office COM 尝试页面渲染；若不可用请下载原文件。",
                ),
            ),
        )
        return BuiltPreview(result=result)

    if data.get("binary"):
        result = _make_result(
            target=target,
            stat=stat,
            sha=sha,
            download_url=download_url,
            mode=MODE_DOWNLOAD_ONLY,
            renderer="",
            renderer_version="",
            fidelity=FIDELITY_LIMITED,
            warnings=(
                PreviewWarning(
                    "binary_preview_unavailable",
                    "该格式暂无可用的预览渲染器；请下载原文件查看。",
                ),
            ),
        )
        return BuiltPreview(result=result)

    if suffix in _HTML_SUFFIXES:
        from blank_api.services.html_preview import build_html_bundle

        content = str(data.get("content") or "")
        try:
            bundle, issues = build_html_bundle(root, relative, content)
            warnings = [PreviewWarning(code, message) for code, message in issues]
            if data.get("truncated"):
                warnings.append(
                    PreviewWarning("content_truncated", "文件较大，内容预览只显示前一部分；完整内容请下载原文件。")
                )
            result = _make_result(
                target=target,
                stat=stat,
                sha=sha,
                download_url=download_url,
                mode=MODE_STRUCTURED_PREVIEW,
                renderer="sandbox-html",
                renderer_version="",
                fidelity=FIDELITY_LIMITED,
                warnings=tuple(warnings),
                content_format="html",
            )
            return BuiltPreview(
                result=result,
                content=content,
                html=bundle,
                truncated=bool(data.get("truncated")),
                summary="HTML 页面",
            )
        except Exception:  # noqa: BLE001 - 打包失败退回原始 srcDoc，不挡住阅读
            warnings = [PreviewWarning("html_bundle_failed", "HTML 资源打包失败，退回原始源码静态预览。")]
            result = _make_result(
                target=target,
                stat=stat,
                sha=sha,
                download_url=download_url,
                mode=MODE_STRUCTURED_PREVIEW,
                renderer="sandbox-html",
                renderer_version="",
                fidelity=FIDELITY_LIMITED,
                warnings=tuple(warnings),
                content_format="html",
            )
            return BuiltPreview(result=result, content=content, truncated=bool(data.get("truncated")))

    warnings: list[PreviewWarning] = []
    if data.get("truncated"):
        warnings.append(
            PreviewWarning("content_truncated", "文件较大，内容预览只显示前一部分；完整内容请下载原文件。")
        )
    result = _make_result(
        target=target,
        stat=stat,
        sha=sha,
        download_url=download_url,
        mode=MODE_STRUCTURED_PREVIEW,
        renderer="text",
        renderer_version="",
        fidelity=FIDELITY_LIMITED,
        warnings=tuple(warnings),
        content_format=_text_format(suffix),
    )
    return BuiltPreview(result=result, truncated=bool(data.get("truncated")))


def _cache_root() -> Path:
    raw = str(get_settings().preview_cache_dir or "./data/preview-cache").strip()
    root = Path(raw)
    if not root.is_absolute():
        # 相对路径以 services/api 为基准，不依赖后端进程 cwd。
        root = Path(__file__).resolve().parents[3] / root
    return root.resolve()


def preview_cache_key(
    project_id: str,
    sha: str,
    *,
    renderer: str = RENDERER_POWERPOINT,
    version: str = RENDERER_VERSION,
    options: str = "pdf",
) -> str:
    raw = f"{CACHE_VERSION}:{project_id}:{sha}:{renderer}:{version}:{options}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def preview_document_url(project_id: str, preview_id: str) -> str:
    return (
        f"/api/v1/projects/{quote(project_id)}/artifact-preview/"
        f"{quote(preview_id)}/document.pdf"
    )


def _meta_path(preview_id: str) -> Path:
    return _cache_root() / preview_id / "meta.json"


def _document_path(preview_id: str) -> Path:
    return _cache_root() / preview_id / "document.pdf"


def _read_meta(preview_id: str) -> dict | None:
    if not _PREVIEW_ID.fullmatch(preview_id):
        return None
    path = _meta_path(preview_id)
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(meta, dict) or meta.get("cache_version") != CACHE_VERSION:
        return None
    return meta


def load_cached_visual_preview(project_id: str, preview_id: str) -> PreviewResult | None:
    """按 preview_id 读缓存；项目不一致或文件缺失都返回 None。"""
    meta = _read_meta(preview_id)
    if not meta or meta.get("project_id") != project_id:
        return None
    if not _document_path(preview_id).exists():
        return None
    try:
        pages = tuple(
            PreviewPage(
                index=int(row["index"]),
                width=float(row["width"]),
                height=float(row["height"]),
            )
            for row in meta.get("pages") or ()
        )
    except (KeyError, TypeError, ValueError):
        return None
    if not pages:
        return None
    renderer = str(meta.get("renderer") or RENDERER_POWERPOINT)
    return PreviewResult(
        file_name=str(meta.get("file_name") or "document.pdf"),
        mime=_mime(str(meta.get("file_name") or "document.pdf")),
        size=int(meta.get("size") or 0),
        sha256=str(meta.get("sha256") or ""),
        mode=MODE_CONVERTED_RENDER,
        renderer=renderer,
        renderer_version=str(meta.get("renderer_version") or RENDERER_VERSION),
        fidelity=FIDELITY_HIGH,
        original_download_url=str(meta.get("original_download_url") or ""),
        document_url=preview_document_url(project_id, preview_id),
        pages=pages,
        warnings=(_converted_limits(renderer),),
    )


def cached_visual_preview(
    project_id: str,
    sha: str,
    *,
    renderer: str,
    version: str = RENDERER_VERSION,
) -> tuple[str, PreviewResult] | None:
    preview_id = preview_cache_key(project_id, sha, renderer=renderer, version=version)
    result = load_cached_visual_preview(project_id, preview_id)
    return (preview_id, result) if result is not None else None


def preview_document_path(project_id: str, preview_id: str) -> Path | None:
    """预览 PDF 的安全路径：preview_id 必须是十六进制摘要且属于当前项目。"""
    meta = _read_meta(preview_id)
    if not meta or meta.get("project_id") != project_id:
        return None
    target = _document_path(preview_id)
    return target if target.exists() else None


def _cleanup_cache(root: Path) -> None:
    cutoff = time.time() - CACHE_TTL_SECONDS
    # 崩溃/超时留下的临时 PDF 一小时后就该清掉，别让 _tmp 长成垃圾场。
    tmp_dir = root / "_tmp"
    if tmp_dir.is_dir():
        for item in tmp_dir.iterdir():
            try:
                if item.is_file() and item.stat().st_mtime < time.time() - 3600:
                    item.unlink()
            except OSError:
                continue
    entries: list[tuple[float, Path]] = []
    try:
        children = list(root.iterdir())
    except OSError:
        return
    for child in children:
        if not child.is_dir() or child.name == "_tmp":
            continue
        try:
            modified = child.stat().st_mtime
        except OSError:
            continue
        if modified < cutoff:
            shutil.rmtree(child, ignore_errors=True)
            continue
        entries.append((modified, child))
    entries.sort(key=lambda item: item[0])
    for _, child in entries[: max(0, len(entries) - CACHE_MAX_ENTRIES)]:
        shutil.rmtree(child, ignore_errors=True)


def _store_office_preview(
    *,
    project_id: str,
    source: Path,
    sha: str,
    pages: tuple[tuple[int, float, float], ...],
    pdf_path: Path,
    download_url: str,
    renderer: str,
) -> PreviewResult:
    preview_id = preview_cache_key(project_id, sha, renderer=renderer, version=RENDERER_VERSION)
    target_dir = _cache_root() / preview_id
    target_dir.mkdir(parents=True, exist_ok=True)
    document = target_dir / "document.pdf"
    os.replace(pdf_path, document)
    meta = {
        "cache_version": CACHE_VERSION,
        "project_id": project_id,
        "file_name": source.name,
        "size": source.stat().st_size,
        "sha256": sha,
        "original_download_url": download_url,
        "renderer": renderer,
        "renderer_version": RENDERER_VERSION,
        "pages": [
            {"index": index, "width": width, "height": height}
            for index, width, height in pages
        ],
        "created_at": time.time(),
    }
    tmp_meta = target_dir / "meta.json.tmp"
    tmp_meta.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp_meta, target_dir / "meta.json")
    _cleanup_cache(_cache_root())
    result = load_cached_visual_preview(project_id, preview_id)
    if result is None:  # pragma: no cover - 刚写入就坏说明磁盘异常
        raise RenderFailure("cache_write_failed", "预览缓存写入后无法读取")
    return result


def build_office_visual_preview(
    root: Path | str,
    relative: str,
    project_id: str,
    *,
    sha: str,
    download_url: str,
    renderer: str,
) -> PreviewResult:
    """DOCX/XLSX/PPTX → 对应 Office COM → PDF，并写入缓存。

    调用方必须在子线程里跑；本函数内部再给 COM 子进程设超时。
    """
    source = resolve_inside(root, relative)
    cached = cached_visual_preview(project_id, sha, renderer=renderer)
    if cached is not None:
        return cached[1]
    cache_root = _cache_root()
    tmp = new_temp_pdf(cache_root)
    try:
        if renderer == RENDERER_POWERPOINT:
            render_powerpoint_to_pdf(source, tmp)
        else:
            render_office_to_pdf(source, tmp, renderer=renderer)
        pages = pdf_page_info(tmp)
        return _store_office_preview(
            project_id=project_id,
            source=source,
            sha=sha,
            pages=pages,
            pdf_path=tmp,
            download_url=download_url,
            renderer=renderer,
        )
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def build_powerpoint_visual_preview(
    root: Path | str,
    relative: str,
    project_id: str,
    *,
    sha: str,
    download_url: str,
) -> PreviewResult:
    """兼容旧调用：PPTX/PPT → PowerPoint COM → PDF。"""
    return build_office_visual_preview(
        root,
        relative,
        project_id,
        sha=sha,
        download_url=download_url,
        renderer=RENDERER_POWERPOINT,
    )


def with_warning(result: PreviewResult, warning: PreviewWarning) -> PreviewResult:
    return replace(result, warnings=result.warnings + (warning,))


def download_only_preview(
    root: Path | str,
    relative: str,
    *,
    download_url: str,
    code: str = "preview_unavailable",
    message: str = "预览暂不可用；请下载原文件查看。",
) -> BuiltPreview:
    """预览构建失败/超时时的安全回执：只给文件事实和下载入口。"""
    target = resolve_inside(root, relative)
    stat = target.stat()
    result = _make_result(
        target=target,
        stat=stat,
        sha="",
        download_url=download_url,
        mode=MODE_DOWNLOAD_ONLY,
        renderer="",
        renderer_version="",
        fidelity=FIDELITY_LIMITED,
        warnings=(PreviewWarning(code, message),),
    )
    return BuiltPreview(result=result)


def _office_preview(target: Path, stat, sha: str, download_url: str, suffix: str) -> BuiltPreview:
    from blank_api.services.office_preview import extract_docx_html, extract_structured_preview

    summary = ""
    text = ""
    html = ""
    extracted: dict = {}
    try:
        extracted = extract_structured_preview(target)
        text = str(extracted.get("text") or "")
        summary = str(extracted.get("summary") or "")
    except Exception:  # noqa: BLE001 - 坏文件/加密文件按下载处理
        text = ""
    if text and suffix == ".docx":
        try:
            html = extract_docx_html(target) or ""
        except Exception:  # noqa: BLE001 - 版式 HTML 失败不挡住文本预览
            html = ""

    code, message = _OFFICE_WARNINGS[suffix]
    if not text:
        result = _make_result(
            target=target,
            stat=stat,
            sha=sha,
            download_url=download_url,
            mode=MODE_DOWNLOAD_ONLY,
            renderer="",
            renderer_version="",
            fidelity=FIDELITY_LIMITED,
            warnings=(
                PreviewWarning(
                    "structured_preview_failed",
                    "这份 Office 文件当前抽不出可读内容（可能损坏或加密）；请下载原文件查看。",
                ),
            ),
        )
        return BuiltPreview(result=result)

    warnings = [PreviewWarning(code, message)]
    if extracted.get("truncated"):
        warnings.append(
            PreviewWarning("content_truncated", "文件较大，内容预览只显示前一部分；完整内容请下载原文件。")
        )
    result = _make_result(
        target=target,
        stat=stat,
        sha=sha,
        download_url=download_url,
        mode=MODE_STRUCTURED_PREVIEW,
        renderer=_OFFICE_RENDERERS[suffix],
        renderer_version="",
        fidelity=FIDELITY_LIMITED,
        warnings=tuple(warnings),
        content_format="html" if html else "markdown",
    )
    return BuiltPreview(
        result=result,
        content=text,
        html=html,
        truncated=bool(extracted.get("truncated")),
        summary=summary,
        legacy_preview="office",
    )


@lru_cache(maxsize=1)
def renderer_capabilities() -> tuple[RendererCapability, ...]:
    """探测当前机器可用的预览渲染器。只报告事实，不因缺失假装能渲染。"""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    powerpoint_ok, powerpoint_reason = office_powerpoint_status()
    word_ok, word_reason = office_word_status()
    excel_ok, excel_reason = office_excel_status()
    worker = Path(__file__).resolve().parents[5] / "web" / "public" / "pdf.worker.min.mjs"
    return (
        RendererCapability("structured", True, "builtin", "内置文本/表格解析器可用"),
        RendererCapability("image", True, "browser", "浏览器图片渲染可用"),
        RendererCapability(
            "libreoffice",
            bool(soffice),
            "",
            "" if soffice else "未检测到 soffice / libreoffice；Office 页面渲染不可用",
        ),
        RendererCapability(
            "powerpoint_com",
            powerpoint_ok,
            RENDERER_VERSION if powerpoint_ok else "",
            powerpoint_reason,
        ),
        RendererCapability(
            "word_com",
            word_ok,
            RENDERER_VERSION if word_ok else "",
            word_reason,
        ),
        RendererCapability(
            "excel_com",
            excel_ok,
            RENDERER_VERSION if excel_ok else "",
            excel_reason,
        ),
        RendererCapability(
            "pdfjs",
            worker.exists(),
            "worker" if worker.exists() else "",
            "" if worker.exists() else "前端 PDF.js worker 尚未生成（需运行前端构建/准备脚本）",
        ),
    )
