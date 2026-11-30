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
import mimetypes
import shutil
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path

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
                    "pdf_renderer_unavailable",
                    "PDF 页面渲染将在 Phase B 接入 PDF.js；当前可下载原文件查看。",
                ),
            ),
        )
        return BuiltPreview(result=result)

    if suffix in _OFFICE_RENDERERS:
        return _office_preview(target, stat, sha, download_url, suffix)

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

    warnings: list[PreviewWarning] = []
    if suffix in _HTML_SUFFIXES:
        warnings.append(
            PreviewWarning(
                "scripts_blocked",
                "HTML 以最严格 sandbox 静态展示：脚本、表单、自动下载和相对路径资源都不会加载。",
            )
        )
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
        renderer="sandbox-html" if suffix in _HTML_SUFFIXES else "text",
        renderer_version="",
        fidelity=FIDELITY_LIMITED,
        warnings=tuple(warnings),
        content_format=_text_format(suffix),
    )
    return BuiltPreview(result=result, truncated=bool(data.get("truncated")))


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
    return (
        RendererCapability("structured", True, "builtin", "内置文本/表格解析器可用"),
        RendererCapability("image", True, "browser", "浏览器图片渲染可用"),
        RendererCapability(
            "libreoffice",
            bool(soffice),
            "",
            "" if soffice else "未检测到 soffice / libreoffice；Office 页面渲染不可用",
        ),
        RendererCapability("office_com", False, "", "Phase B 接入 Windows Office COM 导出"),
        RendererCapability("pdfjs", False, "", "Phase B 接入 PDF.js 页面渲染"),
    )
