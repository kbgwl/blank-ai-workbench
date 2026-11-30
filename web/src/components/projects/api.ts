import { API_V1, ApiError, errorCode, errorMessage, jsonInit, parseJson, request, toApiError } from "@/lib/http";

export type Workspace = {
  id: string;
  label: string;
  path: string;
  is_active: boolean;
};

export type Project = {
  id: string;
  name: string;
  description: string;
  workspaces: Workspace[];
};

export type TreeEntry = {
  name: string;
  path: string;
  is_dir: boolean;
  size: number | null;
};

export type TreeResponse = {
  root: string;
  path: string;
  entries: TreeEntry[];
};

/** v6 预览模式：原生页面 / 转换后的页面 / 结构化内容 / 仅下载。 */
export type PreviewMode = "native_render" | "converted_render" | "structured_preview" | "download_only";
export type PreviewFidelity = "exact" | "high" | "limited";

export type PreviewWarning = {
  code: string;
  message: string;
};

export type PreviewPage = {
  index: number;
  width: number;
  height: number;
  asset_url: string;
  thumbnail_url: string;
};

export type PreviewResult = {
  file_name: string;
  mime: string;
  size: number;
  sha256: string;
  mode: PreviewMode;
  renderer: string;
  renderer_version: string;
  fidelity: PreviewFidelity;
  original_download_url: string;
  /** 转换渲染/原生 PDF 的文档 URL；结构化为空串。 */
  document_url: string;
  pages: PreviewPage[];
  warnings: PreviewWarning[];
  content_format: string;
};

export type FileContent = {
  path: string;
  size: number;
  encoding: string;
  binary: boolean;
  truncated: boolean;
  content: string;
  message: string;
  /** 后端抽取型预览：office = docx/xlsx/pptx 的文本层（markdown）。 */
  preview?: string;
  /** docx 的版式预览 HTML（字号、对齐、表格按原文档还原）。 */
  html?: string;
  /** v6 结构化预览契约；缺省表示旧后端，前端退回扩展名推断。 */
  preview_result?: PreviewResult;
};

export { ApiError, errorMessage, errorCode };

/** Backend errors always carry {code, message}; keep both for targeted handling. */
export function errorDetails(error: unknown): { code: string; message: string } {
  return { code: errorCode(error), message: errorMessage(error) };
}

const api = API_V1;

export function fetchProjects(): Promise<Project[]> {
  return request<Project[]>(`${api}/projects`, { cache: "no-store" });
}

export function createProject(input: { name: string; description: string }): Promise<Project> {
  return request<Project>(`${api}/projects`, {
    method: "POST",
    ...jsonInit,
    body: JSON.stringify(input),
  });
}

export function updateProject(
  id: string,
  input: { name?: string; description?: string; pinned?: boolean; position?: number },
): Promise<Project> {
  return request<Project>(`${api}/projects/${id}`, {
    method: "PATCH",
    ...jsonInit,
    body: JSON.stringify(input),
  });
}

export function deleteProject(id: string): Promise<void> {
  return request<void>(`${api}/projects/${id}`, { method: "DELETE" });
}

export function bindWorkspace(id: string, input: { path: string; label?: string }): Promise<Workspace> {
  return request<Workspace>(`${api}/projects/${id}/workspaces`, {
    method: "POST",
    ...jsonInit,
    body: JSON.stringify(input),
  });
}

export function unbindWorkspace(projectId: string, workspaceId: string): Promise<void> {
  return request<void>(`${api}/projects/${projectId}/workspaces/${workspaceId}`, { method: "DELETE" });
}

/** 切换项目当前在哪个目录里干活。返回整个项目：活动标记是"换了一个"，不是"多了一个"。 */
export function activateWorkspace(projectId: string, workspaceId: string): Promise<Project> {
  return request<Project>(`${api}/projects/${projectId}/workspaces/${workspaceId}/activate`, {
    method: "POST",
    ...jsonInit,
  });
}

/**
 * 取一次未打码的真实路径。
 *
 * 列表接口有意只给 `<workspace:目录名>`：投屏或截图时不该顺手暴露主机上装了什么。
 * 这个函数只在用户点开某一行时才调，属于"我主动要看"。
 */
export function revealWorkspacePath(projectId: string, workspaceId: string): Promise<string> {
  return request<{ id: string; path: string }>(
    `${api}/projects/${projectId}/workspaces/${workspaceId}/path`,
    { cache: "no-store" },
  ).then((row) => row.path);
}

export function fetchTree(projectId: string, path = "", depth = 1): Promise<TreeResponse> {
  const query = `path=${encodeURIComponent(path)}&depth=${depth}`;
  return request<TreeResponse>(`${api}/projects/${projectId}/tree?${query}`, { cache: "no-store" });
}

export function fetchFile(projectId: string, path: string): Promise<FileContent> {
  return request<FileContent>(`${api}/projects/${projectId}/file?path=${encodeURIComponent(path)}`, {
    cache: "no-store",
    // 后端抽取文档时若卡住，前端不能永远转圈：15 秒后退回一次可解释的失败。
    signal: AbortSignal.timeout(15_000),
  });
}

/** v6 Phase B：请求页面级预览（PPTX 可能触发 PowerPoint COM，耗时较长）。 */
export function fetchArtifactPreview(projectId: string, path: string): Promise<PreviewResult> {
  return request<PreviewResult>(
    `${api}/projects/${projectId}/artifact-preview?path=${encodeURIComponent(path)}`,
    { cache: "no-store", signal: AbortSignal.timeout(180_000) },
  );
}

/** 取已渲染的预览 PDF 字节；比 `request` 多一层，因为响应不是 JSON。 */
export async function fetchPreviewDocument(projectId: string, previewId: string): Promise<ArrayBuffer> {
  let response: Response;
  try {
    response = await fetch(
      `${api}/projects/${projectId}/artifact-preview/${encodeURIComponent(previewId)}/document.pdf`,
      { cache: "no-store" },
    );
  } catch {
    throw new ApiError("无法连接后端服务", "network_error", 0);
  }
  if (!response.ok) {
    const text = await response.text();
    throw toApiError(response.status, text ? parseJson(text) : null);
  }
  return response.arrayBuffer();
}

export async function fetchFileRaw(projectId: string, path: string): Promise<Blob> {
  let response: Response;
  try {
    response = await fetch(`${api}/projects/${projectId}/file/raw?path=${encodeURIComponent(path)}`, { cache: "no-store" });
  } catch {
    throw new ApiError("无法连接后端服务", "network_error", 0);
  }
  if (!response.ok) {
    const text = await response.text();
    throw toApiError(response.status, text ? parseJson(text) : null);
  }
  return response.blob();
}

// 后端在没有 is_active 工作区时回落到第一个工作区，这里保持一致。
export function activeWorkspace(project: Project | null): Workspace | null {
  if (!project || project.workspaces.length === 0) return null;
  return project.workspaces.find((workspace) => workspace.is_active) ?? project.workspaces[0];
}
