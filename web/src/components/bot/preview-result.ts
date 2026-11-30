import type { PreviewFidelity, PreviewMode, PreviewResult } from "../projects/api";

/** 预览模式的用户可见名称：必须能一眼看出“这是原版式还是内容预览”。 */
export function previewModeLabel(mode: PreviewMode): string {
  if (mode === "native_render") return "原生渲染";
  if (mode === "converted_render") return "转换渲染";
  if (mode === "structured_preview") return "内容预览";
  return "原文件下载";
}

export function previewFidelityLabel(fidelity: PreviewFidelity): string {
  if (fidelity === "exact") return "原版式";
  if (fidelity === "high") return "高保真";
  return "版式有限";
}

/** 顶栏一行字：模式 + 保真度。 */
export function previewHeadline(result: PreviewResult): string {
  return `${previewModeLabel(result.mode)} · ${previewFidelityLabel(result.fidelity)}`;
}

/** 有渲染器才显示；内置 text / browser-image 不占一行。 */
export function previewRendererLabel(result: PreviewResult): string {
  const renderer = String(result.renderer || "").trim();
  if (!renderer || renderer === "text" || renderer === "browser-image" || renderer === "sandbox-html") {
    return "";
  }
  const version = String(result.renderer_version || "").trim();
  return version ? `渲染器：${renderer} ${version}` : `渲染器：${renderer}`;
}

/** 警告去重保序：同一句只显示一次，避免后端多条同类 warning 刷屏。 */
export function previewWarningMessages(result: PreviewResult): string[] {
  const seen = new Set<string>();
  const rows: string[] = [];
  for (const warning of result.warnings ?? []) {
    const message = String(warning.message || "").trim();
    if (!message || seen.has(message)) continue;
    seen.add(message);
    rows.push(message);
  }
  return rows;
}

export function isVisualPreview(result: PreviewResult): boolean {
  return result.mode === "native_render" || result.mode === "converted_render";
}

export function isDownloadOnly(result: PreviewResult): boolean {
  return result.mode === "download_only";
}

/** 从转换渲染的 document_url 里取出 preview_id；不是缓存 PDF 返回空串。 */
export function previewDocumentId(result: PreviewResult): string {
  const match = String(result.document_url || "").match(
    /\/artifact-preview\/([0-9a-f]{40})\/document\.pdf(?:\?.*)?$/,
  );
  return match?.[1] ?? "";
}

/** 原生 PDF 走 /file/raw；转换渲染走缓存 PDF。 */
export function previewUsesCachedPdf(result: PreviewResult): boolean {
  return previewDocumentId(result) !== "";
}
