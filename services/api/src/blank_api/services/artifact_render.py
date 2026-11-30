# -*- coding: utf-8 -*-
"""产物页面渲染器（v6 Phase B/C）。

接入 Windows 已安装的 Office COM：只读打开、强制禁用宏、无窗口、导出 PDF。
所有转换都在独立 PowerShell 子进程里跑，主进程不碰 COM；超时会杀掉整棵子进程树，
脚本退出后再清掉本次新起的 Office 进程，避免 Excel/Word 残留在后台。

没有渲染器时这里只返回“不可用”，调用方必须退回结构化预览或下载，不能假装
已经渲染出页面。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

RENDERER_POWERPOINT = "powerpoint_com"
RENDERER_WORD = "word_com"
RENDERER_EXCEL = "excel_com"
RENDERER_VERSION = "office-com-export-pdf-2"
MAX_SOURCE_BYTES = 200 * 1024 * 1024
MAX_PAGES = 200
DEFAULT_TIMEOUT_SECONDS = 120.0

_RENDERER_LABELS = {
    RENDERER_POWERPOINT: "PowerPoint",
    RENDERER_WORD: "Word",
    RENDERER_EXCEL: "Excel",
}
_RENDERER_EXES = {
    RENDERER_POWERPOINT: "POWERPNT.EXE",
    RENDERER_WORD: "WINWORD.EXE",
    RENDERER_EXCEL: "EXCEL.EXE",
}
_RENDERER_SCRIPTS = {
    RENDERER_POWERPOINT: Path(__file__).with_name("renderers") / "office_powerpoint.ps1",
    RENDERER_WORD: Path(__file__).with_name("renderers") / "office_word.ps1",
    RENDERER_EXCEL: Path(__file__).with_name("renderers") / "office_excel.ps1",
}
OFFICE_RENDERERS = {
    ".pptx": RENDERER_POWERPOINT,
    ".ppt": RENDERER_POWERPOINT,
    ".docx": RENDERER_WORD,
    ".doc": RENDERER_WORD,
    ".xlsx": RENDERER_EXCEL,
    ".xls": RENDERER_EXCEL,
}


@dataclass(frozen=True)
class RenderFailure(Exception):
    code: str
    message: str

    def __str__(self) -> str:  # pragma: no cover - 只用于日志
        return f"{self.code}: {self.message}"


def _powershell() -> str:
    return shutil.which("powershell.exe") or shutil.which("powershell") or ""


def renderer_for_suffix(suffix: str) -> str | None:
    return OFFICE_RENDERERS.get(str(suffix or "").lower())


def renderer_label(renderer: str) -> str:
    return _RENDERER_LABELS.get(renderer, "Office")


def _office_status(renderer: str) -> tuple[bool, str]:
    label = renderer_label(renderer)
    exe = _RENDERER_EXES.get(renderer, "")
    if sys.platform != "win32":
        return False, f"{label} COM 仅在 Windows 上可用"
    if not _powershell():
        return False, "未找到 powershell.exe，无法启动 COM 渲染器"
    if not exe:
        return False, f"未知的 Office 渲染器：{renderer}"
    try:
        import winreg

        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(
                    hive,
                    rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}",
                ) as key:
                    value = str(winreg.QueryValueEx(key, "")[0] or "")
                    if value and Path(value).exists():
                        return True, f"{label} COM 可用（只读打开，强制禁用宏，导出 PDF）"
            except OSError:
                continue
    except ImportError:  # pragma: no cover - 非 Windows
        pass
    for folder in (
        Path(r"C:\Program Files\Microsoft Office\root\Office16"),
        Path(r"C:\Program Files (x86)\Microsoft Office\root\Office16"),
    ):
        if (folder / exe).exists():
            return True, f"{label} COM 可用（只读打开，强制禁用宏，导出 PDF）"
    return False, f"未检测到 {label}；页面渲染不可用"


def office_status_for(renderer: str) -> tuple[bool, str]:
    return _office_status(renderer)


def office_powerpoint_status() -> tuple[bool, str]:
    return _office_status(RENDERER_POWERPOINT)


def office_word_status() -> tuple[bool, str]:
    return _office_status(RENDERER_WORD)


def office_excel_status() -> tuple[bool, str]:
    return _office_status(RENDERER_EXCEL)


def _kill_tree(pid: int) -> None:
    """只杀这一棵渲染器进程树，不做全局 taskkill。"""
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
    except Exception:  # noqa: BLE001 - 清理失败不能覆盖原始渲染错误
        pass


def render_office_to_pdf(
    source: Path,
    output: Path,
    *,
    renderer: str,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> None:
    """用对应 Office COM 把 DOCX/XLSX/PPTX 导出成 PDF。

    子进程失败、超时、文件不存在都抛 ``RenderFailure``，由调用方降级。
    """
    label = renderer_label(renderer)
    script = _RENDERER_SCRIPTS.get(renderer)
    source = Path(source)
    output = Path(output)
    if not source.exists():
        raise RenderFailure("source_missing", "原文件不存在")
    if source.stat().st_size > MAX_SOURCE_BYTES:
        raise RenderFailure("file_too_large", f"原文件超过 {MAX_SOURCE_BYTES // (1024 * 1024)}MB，未渲染")
    shell = _powershell()
    if not shell:
        raise RenderFailure("renderer_unavailable", "未找到 powershell.exe")
    if sys.platform != "win32":
        raise RenderFailure("renderer_unavailable", f"{label} COM 仅在 Windows 上可用")
    if script is None or not script.exists():
        raise RenderFailure("renderer_unavailable", f"缺少 {label} 渲染脚本")

    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    command = [
        shell,
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "-Source",
        str(source),
        "-Output",
        str(output),
    ]
    startupinfo = None
    if os.name == "nt":
        # 不能用 CREATE_NO_WINDOW：Office COM 在无窗口站里会返回空对象。
        # 用 STARTF_USESHOWWINDOW + SW_HIDE 隐藏控制台，同时保留可用的桌面会话。
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
    proc = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        startupinfo=startupinfo,
    )
    try:
        _, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc.pid)
        try:
            proc.communicate(timeout=10)
        except Exception:  # noqa: BLE001
            pass
        raise RenderFailure(
            "render_timeout",
            f"{label} 导出超过 {int(timeout)} 秒，已终止渲染进程",
        ) from None
    if proc.returncode != 0 or not output.exists() or output.stat().st_size <= 0:
        detail = " ".join(str(stderr or "").split())[-300:]
        raise RenderFailure("render_failed", detail or f"{label} 没有生成 PDF")


def render_powerpoint_to_pdf(source: Path, output: Path, *, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> None:
    render_office_to_pdf(source, output, renderer=RENDERER_POWERPOINT, timeout=timeout)


def render_word_to_pdf(source: Path, output: Path, *, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> None:
    render_office_to_pdf(source, output, renderer=RENDERER_WORD, timeout=timeout)


def render_excel_to_pdf(source: Path, output: Path, *, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> None:
    render_office_to_pdf(source, output, renderer=RENDERER_EXCEL, timeout=timeout)


def pdf_page_info(path: Path) -> tuple[tuple[int, float, float], ...]:
    """用 pypdf 读页数与页面尺寸（点）。坏 PDF 抛 ``RenderFailure``。"""
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        if reader.is_encrypted:
            raise RenderFailure("pdf_encrypted", "导出的 PDF 被加密，无法预览")
        rows: list[tuple[int, float, float]] = []
        for index, page in enumerate(reader.pages):
            box = page.mediabox
            rows.append((index, float(box.width), float(box.height)))
        if not rows:
            raise RenderFailure("pdf_empty", "导出的 PDF 没有页面")
        if len(rows) > MAX_PAGES:
            raise RenderFailure("too_many_pages", f"页面数 {len(rows)} 超过预览上限 {MAX_PAGES}")
        return tuple(rows)
    except RenderFailure:
        raise
    except Exception as exc:  # noqa: BLE001 - 坏文件统一降级
        raise RenderFailure("pdf_invalid", f"PDF 校验失败：{exc}") from None


def new_temp_pdf(cache_root: Path) -> Path:
    tmp_dir = cache_root / "_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    return tmp_dir / f"render-{uuid.uuid4().hex}.pdf"
