# -*- coding: utf-8 -*-
"""压缩包预览：只列目录，不解压、不落盘。

ZIP 不做页面渲染；能做的是安全地列出条目、大小和可疑路径。解压炸弹与路径穿越
在列表阶段就标出来，绝不自动解压到工作区。
"""
from __future__ import annotations

import zipfile
from pathlib import Path

MAX_ENTRIES = 200
MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_RATIO = 200


def build_zip_manifest(path: Path) -> tuple[str, list[tuple[str, str]]]:
    """返回 (Markdown 目录, [(warning_code, message)])。坏包返回空目录。"""
    warnings: list[tuple[str, str]] = []
    try:
        archive = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile):
        return "", [("zip_invalid", "压缩包损坏或不是 ZIP 格式；请下载原文件查看。")]
    with archive:
        infos = archive.infolist()
        if not infos:
            return "", [("zip_empty", "压缩包是空的。")]
        total = sum(max(0, info.file_size) for info in infos)
        if total > MAX_UNCOMPRESSED_BYTES:
            warnings.append(
                (
                    "zip_bomb_risk",
                    f"解压后约 {total / (1024 * 1024):.1f}MB，超过预览上限 "
                    f"{MAX_UNCOMPRESSED_BYTES // (1024 * 1024)}MB；未解压，只列目录。",
                )
            )
        unsafe = []
        for info in infos:
            normalized = info.filename.replace("\\", "/")
            candidate = Path(normalized)
            if normalized.startswith("/") or candidate.is_absolute() or ".." in candidate.parts:
                unsafe.append(info.filename)
        if unsafe:
            warnings.append(
                (
                    "zip_unsafe_paths",
                    f"发现 {len(unsafe)} 个可疑路径（绝对路径或 ..），未解压；"
                    "下载后请用可信工具打开。",
                )
            )
        ratio = (total / max(1, path.stat().st_size)) if path.exists() else 0
        if ratio > MAX_RATIO:
            warnings.append(
                (
                    "zip_compression_ratio",
                    f"压缩比约 {ratio:.0f}:1，可能是解压炸弹；未解压，只列目录。",
                )
            )
        lines = [f"# 压缩包目录：{path.name}", "", "未解压，仅列出条目。", ""]
        for info in infos[:MAX_ENTRIES]:
            name = info.filename.replace("\\", "/")
            if info.is_dir():
                lines.append(f"- `{name}` （目录）")
            else:
                size = info.file_size / 1024
                lines.append(f"- `{name}` · {size:.1f} KB")
        if len(infos) > MAX_ENTRIES:
            warnings.append(
                (
                    "zip_listing_truncated",
                    f"条目共 {len(infos)} 个，只列出前 {MAX_ENTRIES} 个；完整内容请下载。",
                )
            )
        return "\n".join(lines), warnings
