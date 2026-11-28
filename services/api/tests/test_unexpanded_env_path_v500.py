"""ARCH-08b：文件工具拒绝未展开的 Windows 环境变量路径。"""

from __future__ import annotations

from pathlib import Path

import pytest

from blank_api.api.errors import ApiError
from blank_api.services.tools.paths import resolve_for_write


def test_unexpanded_env_path_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ApiError) as caught:
        resolve_for_write(tmp_path, "%SystemDrive%/ProgramData/Microsoft/Windows/Caches/x.db")
    assert caught.value.code == "path_unexpanded_env"
    assert "run_shell" in caught.value.message


def test_normal_percent_name_is_still_allowed(tmp_path: Path) -> None:
    target = resolve_for_write(tmp_path, "100%done.txt")
    assert target.name == "100%done.txt"


def test_plain_relative_path_still_resolves(tmp_path: Path) -> None:
    target = resolve_for_write(tmp_path, "整理/说明.md")
    assert target == (tmp_path / "整理" / "说明.md").resolve()
