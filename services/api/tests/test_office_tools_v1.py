"""原生 Office 工具 doc_read / doc_write 单元测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from blank_api.services.tools import ToolContext
from blank_api.services.tools.office import office_tools


def _tool_map():
    return {tool.name: tool for tool in office_tools()}


@pytest.mark.asyncio
async def test_office_tools_registered_in_registry_keywords() -> None:
    from blank_api.services.tools.registry import ALIASES, DEFERRED_TOOLS

    assert "doc_read" in DEFERRED_TOOLS
    assert "doc_write" in DEFERRED_TOOLS
    assert "doc_read" in ALIASES
    assert "doc_write" in ALIASES


@pytest.mark.asyncio
async def test_docx_xlsx_pptx_roundtrip(tmp_path: Path) -> None:
    tools = _tool_map()
    ctx = ToolContext(root=tmp_path, task_id="t-office", session_factory=None)  # type: ignore[arg-type]

    # 1. Word (.docx)
    w_docx = await tools["doc_write"].handler(
        ctx,
        {"path": "reports/weekly.docx", "content": "# 周报标题\n本周完成了核心模块升级。"},
    )
    assert w_docx.ok is True
    r_docx = await tools["doc_read"].handler(ctx, {"path": "reports/weekly.docx"})
    assert r_docx.ok is True
    assert "周报标题" in r_docx.output
    assert "本周完成了核心模块升级" in r_docx.output

    # 2. Excel (.xlsx)
    w_xlsx = await tools["doc_write"].handler(
        ctx,
        {"path": "reports/summary.xlsx", "content": [["模块", "状态"], ["鉴权", "通过"]]},
    )
    assert w_xlsx.ok is True
    r_xlsx = await tools["doc_read"].handler(ctx, {"path": "reports/summary.xlsx"})
    assert r_xlsx.ok is True
    assert "鉴权 | 通过" in r_xlsx.output

    # 3. PowerPoint (.pptx)
    w_pptx = await tools["doc_write"].handler(
        ctx,
        {
            "path": "reports/deck.pptx",
            "content": [{"title": "季度汇报", "bullets": ["已完成架构拆薄", "已完成安全脱敏"]}],
        },
    )
    assert w_pptx.ok is True
    r_pptx = await tools["doc_read"].handler(ctx, {"path": "reports/deck.pptx"})
    assert r_pptx.ok is True
    assert "季度汇报" in r_pptx.output
    assert "已完成安全脱敏" in r_pptx.output


@pytest.mark.asyncio
async def test_doc_read_blocks_outside_workspace(tmp_path: Path) -> None:
    tools = _tool_map()
    ctx = ToolContext(root=tmp_path, task_id="t-sec", session_factory=None)  # type: ignore[arg-type]
    res = await tools["doc_read"].handler(ctx, {"path": "../outside.docx"})
    assert res.ok is False


class _FakeSession:
    def __init__(self, rows: list) -> None:
        self.rows = rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc) -> bool:
        return False

    def add(self, row) -> None:
        self.rows.append(row)

    async def commit(self) -> None:
        return None


@pytest.mark.asyncio
async def test_doc_write_records_a_file_change(tmp_path: Path) -> None:
    """doc_write 必须落 FileChange：产物/改动面板与证据包都靠这张表。

    真机 doc-writing 任务里 docx/xlsx 写盘成功，但 file_changes 为空，
    结果面板因此认定"没有产物、没有改动"。
    """
    rows: list = []
    tools = _tool_map()
    ctx = ToolContext(
        root=tmp_path,
        task_id="t-office-change",
        session_factory=lambda: _FakeSession(rows),  # type: ignore[arg-type]
    )

    first = await tools["doc_write"].handler(
        ctx, {"path": "docs/plan.docx", "content": "# 标题\n正文"}
    )
    assert first.ok is True
    assert first.data["change_type"] == "created"
    assert first.data["change_id"]
    assert len(rows) == 1
    assert rows[0].path == "docs/plan.docx"
    assert rows[0].change_type == "created"
    assert rows[0].backup_path == ""

    second = await tools["doc_write"].handler(
        ctx, {"path": "docs/plan.docx", "content": "# 标题\n改过的正文"}
    )
    assert second.ok is True
    assert second.data["change_type"] == "modified"
    backup_rel = str(second.data["backup_path"])
    assert backup_rel
    assert (tmp_path / backup_rel).exists(), backup_rel
    assert len(rows) == 2
    assert rows[1].change_type == "modified"
    assert rows[1].backup_path == backup_rel
