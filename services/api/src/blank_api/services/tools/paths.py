"""Workspace-bound path helpers shared by all tools."""

from __future__ import annotations

import os
import re
import time
from collections.abc import Iterator
from pathlib import Path

from blank_api.api.errors import ApiError
from blank_api.services.workspace import ignored_name, resolve_inside

BACKUP_DIRNAME = ".blank_backups"
MAX_SEARCH_BYTES = 1024 * 1024
# 搜索预算：这个函数是同步的，跑在事件循环里（调用方负责下放线程）。
# 没有预算的话，一次 search_code 就能把整个后端占到不响应 /health。
MAX_SCAN_FILES = 20000
MAX_SCAN_SECONDS = 8.0


def _skipped_dir(name: str) -> bool:
    return ignored_name(name) or name == BACKUP_DIRNAME


def resolve_existing(root: Path, relative: str) -> Path:
    return resolve_inside(root, relative)


# Windows 环境变量写法（%SystemDrive% / %USERPROFILE%）。文件工具收到这种路径时，
# 它是**字面量**——不会像 cmd 那样展开。真机 daily-001 就因此在工作区里造出了
# 一个名为 `%SystemDrive%` 的目录树，被评测判成误改。shell 命令里的变量仍由
# cmd.exe 展开，这里只拦文件工具的直接路径。
_UNEXPANDED_ENV = re.compile(r"%[A-Za-z_][A-Za-z0-9_]*%")


def resolve_for_write(root: Path, relative: str) -> Path:
    """Path safety for files whose parent directories may not exist yet."""
    if _UNEXPANDED_ENV.search(str(relative or "")):
        raise ApiError(
            code="path_unexpanded_env",
            message=(
                "路径里含未展开的环境变量（例如 %SystemDrive%）。文件工具不会展开它，"
                "请改用真实路径，或把这条命令交给 run_shell 由 cmd 展开。"
            ),
            status_code=422,
        )
    candidate = Path(relative)
    if candidate.is_absolute():
        raise ApiError(code="path_escape_denied", message="不允许使用绝对路径", status_code=403)
    if ".." in candidate.parts:
        raise ApiError(code="path_escape_denied", message="不允许越出工作区", status_code=403)
    if not candidate.parts:
        raise ApiError(code="path_invalid", message="文件路径不能为空", status_code=422)
    root_path = Path(root).resolve()
    target = (root_path / candidate.as_posix()).resolve()
    if target != root_path and root_path not in target.parents:
        raise ApiError(code="path_escape_denied", message="目标路径越出工作区", status_code=403)
    if target.is_dir():
        raise ApiError(code="is_a_directory", message="该路径是目录，无法写入", status_code=422)
    return target


def iter_text_files(root: Path, prefix: str = "") -> Iterator[tuple[str, Path]]:
    """Yield workspace-relative text files, honouring the tree ignore list.

    只做遍历与粗筛（大小、目录忽略），不预读文件内容——预读一次、搜索时再读一次，
    等于把 IO 翻倍。解码失败由调用方在读取时跳过。

    文件数与时间都有上限：搜索是同步的，无上限会把事件循环占死。上限按"够用"设计，
    命中通常是前几百个文件的事，扫完两万个还没找到也不值得继续。
    """
    root_path = Path(root).resolve()
    base = resolve_inside(root_path, prefix)
    # prefix 可能直接是个文件（模型很爱写 path="index.html"）。os.walk 对文件一轮都不转，
    # 于是调用方拿到空列表、回一句「未找到匹配结果」——这比慢更糟：模型会据此判定
    # 「文件里确实没有」，换个锚点再搜一遍，白烧好几步。
    if base.is_file():
        try:
            if base.stat().st_size <= MAX_SEARCH_BYTES:
                yield base.relative_to(root_path).as_posix(), base
        except OSError:
            return
        return
    scanned = 0
    deadline = time.monotonic() + MAX_SCAN_SECONDS
    for directory, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if not _skipped_dir(d))
        for filename in sorted(filenames):
            path = Path(directory) / filename
            try:
                if not path.is_file() or path.stat().st_size > MAX_SEARCH_BYTES:
                    continue
            except OSError:
                continue
            scanned += 1
            yield path.relative_to(root_path).as_posix(), path
            if scanned >= MAX_SCAN_FILES or time.monotonic() > deadline:
                return
