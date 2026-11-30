import asyncio
import mimetypes
from dataclasses import asdict
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse

# 能在浏览器里执行的类型：一律按纯文本回。文件面板预览 HTML 走的是 srcDoc + sandbox，
# 不依赖这里的 MIME；直接点开 /file/raw 的人也不该在 API 源上跑仓库里的脚本。
_ACTIVE_SUFFIXES = frozenset(
    {".html", ".htm", ".xhtml", ".svg", ".xml", ".xsl", ".xslt", ".js", ".mjs", ".cjs", ".css"}
)

from blank_api.api.auth import require_token
from blank_api.api.errors import ApiError
from blank_api.deps import DbSession
from blank_api.api.routes.projects import load_project
from blank_api.services.workspace import list_tree, mask_path, read_text_file, resolve_inside

router = APIRouter(prefix="/projects/{project_id}", tags=["files"], dependencies=[Depends(require_token)])


async def _workspace_root(db: DbSession, project_id: str) -> str:
    workspace = (await load_project(db, project_id)).active_workspace
    if workspace is None:
        raise ApiError(code="workspace_not_bound", message="该项目尚未绑定工作区目录", status_code=409)
    return workspace.path


@router.get("/tree")
async def get_tree(
    db: DbSession,
    project_id: str,
    path: str = Query(default=""),
    depth: int = Query(default=2, ge=1, le=6),
) -> dict:
    root = await _workspace_root(db, project_id)
    entries = list_tree(root, path, max_depth=depth)
    return {"root": mask_path(root), "path": path, "entries": [vars(e) for e in entries]}


@router.get("/artifact-preview/capabilities")
async def get_preview_capabilities(db: DbSession, project_id: str) -> dict:
    """当前机器可用的预览渲染器。缺什么就说缺什么，不假装能渲染。"""
    await _workspace_root(db, project_id)
    from blank_api.services.artifact_preview import renderer_capabilities

    return {"renderers": [asdict(item) for item in renderer_capabilities()]}


@router.get("/artifact-preview")
async def get_artifact_preview(db: DbSession, project_id: str, path: str = Query(min_length=1)) -> dict:
    """页面级预览：DOCX/XLSX/PPTX 用对应 Office COM 转 PDF；其余返回 Phase A 契约。

    渲染是长任务（Office 启动 + 导出），放在线程里并在外层再加一道超时；
    失败一定退回结构化/下载，不会返回一个假的 converted_render。
    """
    root = await _workspace_root(db, project_id)
    data = await asyncio.to_thread(read_text_file, root, path)
    download_url = f"/api/v1/projects/{quote(project_id)}/file/raw?path={quote(path)}"
    from blank_api.services.artifact_preview import (
        PreviewWarning,
        build_office_visual_preview,
        build_preview_result,
        with_warning,
    )
    from blank_api.services.artifact_render import RenderFailure, office_status_for, renderer_for_suffix

    built = await asyncio.wait_for(
        asyncio.to_thread(
            build_preview_result,
            root,
            path,
            data,
            download_url=download_url,
        ),
        timeout=15,
    )
    result = built.result
    suffix = str(path).lower().rsplit(".", 1)[-1] if "." in str(path) else ""
    renderer = renderer_for_suffix(f".{suffix}")
    if not renderer:
        return result.to_dict()

    available, reason = office_status_for(renderer)
    if not available:
        return with_warning(
            result,
            PreviewWarning("office_render_unavailable", f"页面渲染不可用：{reason}"),
        ).to_dict()
    if not result.sha256:
        return with_warning(
            result,
            PreviewWarning("office_render_failed", "原文件哈希缺失，无法安全缓存页面预览。"),
        ).to_dict()
    try:
        visual = await asyncio.wait_for(
            asyncio.to_thread(
                build_office_visual_preview,
                root,
                path,
                project_id,
                sha=result.sha256,
                download_url=download_url,
                renderer=renderer,
            ),
            timeout=150,
        )
        return visual.to_dict()
    except asyncio.TimeoutError:
        return with_warning(
            result,
            PreviewWarning("office_render_timeout", "页面渲染超时，已保留内容预览与原文件下载。"),
        ).to_dict()
    except RenderFailure as exc:
        return with_warning(
            result,
            PreviewWarning("office_render_failed", f"页面渲染失败（{exc.code}）：{exc.message}"),
        ).to_dict()
    except Exception as exc:  # noqa: BLE001 - 渲染失败必须降级，不拖垮接口
        return with_warning(
            result,
            PreviewWarning("office_render_failed", f"页面渲染失败：{exc}"),
        ).to_dict()


@router.get("/artifact-preview/{preview_id}/document.pdf")
async def get_artifact_preview_document(
    db: DbSession, project_id: str, preview_id: str
) -> FileResponse:
    """按 preview_id 返回已渲染 PDF；preview_id 必须是缓存摘要且属于当前项目。"""
    await _workspace_root(db, project_id)
    from blank_api.services.artifact_preview import preview_document_path

    target = preview_document_path(project_id, preview_id)
    if target is None:
        raise ApiError(code="preview_not_found", message="预览不存在或已过期", status_code=404)
    return FileResponse(
        target,
        media_type="application/pdf",
        filename=f"{preview_id}.pdf",
        content_disposition_type="inline",
    )


@router.get("/file")
async def get_file(db: DbSession, project_id: str, path: str = Query(min_length=1)) -> dict:
    root = await _workspace_root(db, project_id)
    # 读文件与预览构建都是同步 IO/CPU：放进线程，别让一份大文档或一次慢盘
    # 把整个事件循环卡住（真机：点开 docx 后所有接口一起转圈）。
    data = await asyncio.to_thread(read_text_file, root, path)
    download_url = f"/api/v1/projects/{quote(project_id)}/file/raw?path={quote(path)}"
    from blank_api.services.artifact_preview import build_preview_result, download_only_preview

    try:
        built = await asyncio.wait_for(
            asyncio.to_thread(
                build_preview_result,
                root,
                path,
                data,
                download_url=download_url,
            ),
            timeout=15,
        )
    except Exception:  # noqa: BLE001 - 预览超时/坏文件都退回到下载入口
        built = await asyncio.to_thread(
            download_only_preview,
            root,
            path,
            download_url=download_url,
            code="preview_timeout",
            message="预览构建超时或失败；请下载原文件查看，原文件未被修改。",
        )

    payload = {**data, "preview_result": built.result.to_dict()}
    if built.content:
        payload["binary"] = False
        payload["truncated"] = built.truncated
        payload["content"] = built.content
        if built.legacy_preview:
            payload["preview"] = built.legacy_preview
        if built.html:
            payload["html"] = built.html
            payload["message"] = (
                f"{built.summary}；内容预览，版式未完全还原"
                if built.legacy_preview
                else (built.summary or "内容预览")
            )
        elif built.legacy_preview:
            payload["message"] = f"{built.summary}；内容预览，版式未还原"
        else:
            payload["message"] = built.summary or "内容预览"
    return payload


@router.get("/file/raw")
async def get_file_raw(db: DbSession, project_id: str, path: str = Query(min_length=1)) -> FileResponse:
    root = await _workspace_root(db, project_id)
    target = resolve_inside(root, path)
    if target.is_dir():
        raise ApiError(code="is_a_directory", message="该路径是目录，无法作为文件读取", status_code=422)
    if target.suffix.lower() in _ACTIVE_SUFFIXES:
        media_type = "text/plain; charset=utf-8"
    else:
        media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return FileResponse(target, media_type=media_type, filename=target.name, content_disposition_type="inline")
