# -*- coding: utf-8 -*-
"""HTML 产物预览：把本地 CSS/位图打包成一份可 sandbox 展示的 HTML。

原则：

- 脚本、iframe、object、embed、base 一律移除；
- 只允许工作区内的相对资源，绝对路径/.. /外部 URL 全部丢弃；
- 只内联 CSS 与位图；SVG、字体等可能带脚本/外链的资源不内联；
- 注入严格 CSP（default-src 'none'），即使漏掉某个 URL 也不会联网；
- 总资源有字节上限，超限就停止内联并给出 warning。

这不是浏览器：只求静态版式尽量接近，不执行任何页面逻辑。
"""
from __future__ import annotations

import base64
import html
import mimetypes
import re
from pathlib import Path
from urllib.parse import unquote

from blank_api.services.workspace import resolve_inside

MAX_HTML_BYTES = 2 * 1024 * 1024
MAX_ASSET_BYTES = 1024 * 1024
MAX_TOTAL_INLINE_BYTES = 6 * 1024 * 1024
MAX_ASSETS = 40
MAX_CSS_BYTES = 512 * 1024

_RASTER = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".ico": "image/x-icon",
    ".avif": "image/avif",
}
_SCHEME = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//)", re.I)
_TAG_LINK = re.compile(r"(?is)<link\b[^>]*>")
_TAG_IMG = re.compile(r"(?is)<img\b[^>]*>")
_ATTR = re.compile(r"(?is)([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))")
_CSS_URL = re.compile(r"(?is)url\(\s*(['\"]?)(.*?)\1\s*\)")
_CSP = (
    "<meta http-equiv=\"Content-Security-Policy\" "
    "content=\"default-src 'none'; img-src data:; style-src 'unsafe-inline'; font-src data:;\">"
)


class _State:
    def __init__(self) -> None:
        self.assets = 0
        self.bytes = 0
        self.warnings: list[tuple[str, str]] = []
        self.seen: set[str] = set()

    def warn(self, code: str, message: str) -> None:
        if code in self.seen:
            return
        self.seen.add(code)
        self.warnings.append((code, message))


def _attrs(tag: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for match in _ATTR.finditer(tag):
        name = match.group(1).lower()
        value = match.group(2) if match.group(2) is not None else match.group(3)
        if value is None:
            value = match.group(4) or ""
        out[name] = html.unescape(value)
    return out


def _set_attr(tag: str, name: str, value: str) -> str:
    pattern = re.compile(rf"(?is)(\s{re.escape(name)}\s*=\s*)(?:\"[^\"]*\"|'[^']*'|[^\s>]+)")
    replacement = f' {name}="{html.escape(value, quote=True)}"'
    if pattern.search(tag):
        return pattern.sub(replacement, tag, count=1)
    stripped = tag.rstrip()
    closing = "/>" if stripped.endswith("/>") else ">"
    body = stripped[: -len(closing)]
    return f"{body}{replacement}{closing}"


def _drop_attr(tag: str, name: str) -> str:
    pattern = re.compile(rf"(?is)\s{re.escape(name)}\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)")
    return pattern.sub("", tag)


def _asset_uri(src: str, base: Path, root: Path, state: _State) -> str | None:
    if not src or src.startswith("#"):
        return None
    if src.startswith("data:"):
        # 只允许 data:image 的位图；data:text/html、data:image/svg+xml 一律丢掉。
        if src.lower().startswith("data:image/") and "svg" not in src.lower()[:40]:
            return src
        state.warn("embedded_content_blocked", "已移除 data: 内嵌的非位图资源。")
        return None
    if _SCHEME.match(src):
        state.warn("external_resources_blocked", "外部资源不会加载，已从静态预览中移除。")
        return None
    raw = unquote(src.split("#", 1)[0].split("?", 1)[0])
    if not raw:
        return None
    candidate = (base / raw).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        state.warn("unsafe_resource_path", "资源路径越出工作区，未加载。")
        return None
    suffix = candidate.suffix.lower()
    mime = _RASTER.get(suffix)
    if not mime:
        state.warn(
            "asset_type_blocked",
            f"资源类型 {suffix or '未知'} 不内联（SVG/字体/脚本可能带外链或脚本）。",
        )
        return None
    try:
        size = candidate.stat().st_size
    except OSError:
        return None
    if size > MAX_ASSET_BYTES:
        state.warn("resource_limit", "有资源超过单文件内联上限，未加载。")
        return None
    if state.assets >= MAX_ASSETS:
        state.warn("resource_limit", f"内联资源超过 {MAX_ASSETS} 个，后续资源未加载。")
        return None
    if state.bytes + size > MAX_TOTAL_INLINE_BYTES:
        state.warn("resource_limit", "内联资源总量超过上限，后续资源未加载。")
        return None
    try:
        payload = candidate.read_bytes()
    except OSError:
        return None
    state.assets += 1
    state.bytes += len(payload)
    return f"data:{mime};base64,{base64.b64encode(payload).decode('ascii')}"


def _read_css(href: str, base: Path, root: Path, state: _State, depth: int = 0) -> str:
    if depth > 1 or not href or _SCHEME.match(href):
        state.warn("external_resources_blocked", "外部样式表不会加载。")
        return ""
    raw = unquote(href.split("#", 1)[0].split("?", 1)[0])
    candidate = (base / raw).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        state.warn("unsafe_resource_path", "样式表路径越出工作区，未加载。")
        return ""
    try:
        if candidate.stat().st_size > MAX_CSS_BYTES:
            state.warn("resource_limit", "样式表超过内联上限，未加载。")
            return ""
        css = candidate.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return _inline_css(css, candidate.parent, root, state, depth + 1)


def _inline_css(css: str, base: Path, root: Path, state: _State, depth: int = 0) -> str:
    def import_repl(match: re.Match[str]) -> str:
        state.warn("css_import_blocked", "CSS @import 不会递归加载，已移除。")
        return ""

    css = re.sub(
        r"(?is)@import\s+(?:url\(\s*)?['\"]?([^'\")\s;]+)['\"]?\s*\)?\s*;",
        import_repl,
        css,
    )

    def url_repl(match: re.Match[str]) -> str:
        value = match.group(2).strip()
        if value.startswith("data:image/") and "svg" not in value.lower()[:40]:
            return match.group(0)
        uri = _asset_uri(value, base, root, state)
        return f"url('{uri}')" if uri else "none"

    return _CSS_URL.sub(url_repl, css)


def _inline_style_attrs(text: str, base: Path, root: Path, state: _State) -> str:
    def repl(match: re.Match[str]) -> str:
        quote, css = match.group(2), match.group(3)
        return f"{match.group(1)}{quote}{_inline_css(css, base, root, state)}{quote}"

    return re.sub(r"(?is)(\sstyle\s*=\s*)([\"'])(.*?)\2", repl, text)


def build_html_bundle(root: Path | str, relative: str, text: str) -> tuple[str, list[tuple[str, str]]]:
    """返回 (可 sandbox 展示的 HTML, warnings)。"""
    root_path = Path(root).resolve()
    target = resolve_inside(root_path, relative)
    base = target.parent
    state = _State()
    source = str(text or "")
    truncated = len(source.encode("utf-8", errors="replace")) > MAX_HTML_BYTES
    if truncated:
        source = source[:MAX_HTML_BYTES]
        state.warn("html_truncated", "HTML 超过单次预览上限，只处理前 2MB。")

    source = re.sub(r"(?is)<script\b[^>]*>.*?</script\s*>", "", source)
    source = re.sub(r"(?is)<script\b[^>]*/\s*>", "", source)
    for tag in ("iframe", "object", "embed", "base"):
        source = re.sub(rf"(?is)<{tag}\b[^>]*>.*?</{tag}\s*>", "", source)
        source = re.sub(rf"(?is)<{tag}\b[^>]*/\s*>", "", source)
    source = re.sub(r"(?is)\son[a-z]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", "", source)
    source = re.sub(r"(?is)\s(srcset|imagesrcset)\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", "", source)

    # 本地样式表：内联成 <style>；外部或非样式表：移除。
    def link_repl(match: re.Match[str]) -> str:
        tag = match.group(0)
        attrs = _attrs(tag)
        if "stylesheet" not in attrs.get("rel", "").lower():
            return ""
        css = _read_css(attrs.get("href", ""), base, root_path, state)
        return f"<style>{css}</style>" if css else ""

    source = _TAG_LINK.sub(link_repl, source)

    # 本地位图：内联；外部位图：移除 src。
    def img_repl(match: re.Match[str]) -> str:
        tag = match.group(0)
        attrs = _attrs(tag)
        src = attrs.get("src", "")
        if not src:
            return tag
        uri = _asset_uri(src, base, root_path, state)
        return _set_attr(tag, "src", uri) if uri else _drop_attr(tag, "src")

    source = _TAG_IMG.sub(img_repl, source)
    source = _inline_style_attrs(source, base, root_path, state)
    source = re.sub(
        r"(?is)(<style\b[^>]*>)(.*?)(</style\s*>)",
        lambda m: m.group(1) + _inline_css(m.group(2), base, root_path, state) + m.group(3),
        source,
    )

    if "</head>" in source.lower():
        index = source.lower().rfind("</head>")
        source = source[:index] + _CSP + source[index:]
    elif "<body" in source.lower():
        index = source.lower().find("<body")
        source = source[:index] + "<head>" + _CSP + "</head>" + source[index:]
    else:
        source = _CSP + source

    state.warn("scripts_blocked", "脚本、iframe、object、embed 已移除；预览是静态页面。")
    return source, state.warnings
