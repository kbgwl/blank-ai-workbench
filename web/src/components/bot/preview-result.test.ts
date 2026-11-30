import assert from "node:assert/strict";
import { test } from "node:test";

import type { PreviewResult } from "../projects/api.ts";
import {
  isDownloadOnly,
  isVisualPreview,
  previewFidelityLabel,
  previewHeadline,
  previewDocumentId,
  previewModeLabel,
  previewRendererLabel,
  previewUsesCachedPdf,
  previewWarningMessages,
} from "./preview-result.ts";

function preview(overrides: Partial<PreviewResult> = {}): PreviewResult {
  return {
    file_name: "a.docx",
    mime: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    size: 12,
    sha256: "abc",
    mode: "structured_preview",
    renderer: "python-docx",
    renderer_version: "",
    fidelity: "limited",
    original_download_url: "/api/v1/projects/p/file/raw?path=a.docx",
    document_url: "",
    pages: [],
    warnings: [],
    content_format: "html",
    ...overrides,
  };
}

test("四种模式各有明确名称，不能把内容预览叫成原版式", () => {
  assert.equal(previewModeLabel("native_render"), "原生渲染");
  assert.equal(previewModeLabel("converted_render"), "转换渲染");
  assert.equal(previewModeLabel("structured_preview"), "内容预览");
  assert.equal(previewModeLabel("download_only"), "原文件下载");
  assert.equal(previewHeadline(preview()), "内容预览 · 版式有限");
});

test("保真度标签如实区分原版式、高保真与版式有限", () => {
  assert.equal(previewFidelityLabel("exact"), "原版式");
  assert.equal(previewFidelityLabel("high"), "高保真");
  assert.equal(previewFidelityLabel("limited"), "版式有限");
});

test("渲染器只在有真实渲染器时显示，内置文本解析不冒充渲染器", () => {
  assert.equal(previewRendererLabel(preview()), "渲染器：python-docx");
  assert.equal(previewRendererLabel(preview({ renderer: "text" })), "");
  assert.equal(previewRendererLabel(preview({ renderer: "sandbox-html" })), "");
  assert.equal(previewRendererLabel(preview({ renderer: "libreoffice", renderer_version: "7.6" })), "渲染器：libreoffice 7.6");
});

test("警告去重保序，空消息不占行", () => {
  const rows = previewWarningMessages(
    preview({
      warnings: [
        { code: "a", message: "版式未还原" },
        { code: "b", message: "版式未还原" },
        { code: "c", message: "" },
        { code: "d", message: "宏不会执行" },
      ],
    }),
  );
  assert.deepEqual(rows, ["版式未还原", "宏不会执行"]);
});

test("视觉模式与仅下载按 mode 分流", () => {
  assert.equal(isVisualPreview(preview({ mode: "native_render" })), true);
  assert.equal(isVisualPreview(preview({ mode: "converted_render" })), true);
  assert.equal(isVisualPreview(preview({ mode: "structured_preview" })), false);
  assert.equal(isDownloadOnly(preview({ mode: "download_only" })), true);
});

test("从 document_url 取 preview_id：只认缓存 PDF，原生 PDF 不走缓存", () => {
  const converted = preview({
    document_url: "/api/v1/projects/p/artifact-preview/" + "a".repeat(40) + "/document.pdf",
  });
  assert.equal(previewDocumentId(converted), "a".repeat(40));
  assert.equal(previewUsesCachedPdf(converted), true);

  const native = preview({ document_url: "/api/v1/projects/p/file/raw?path=deck.pdf" });
  assert.equal(previewDocumentId(native), "");
  assert.equal(previewUsesCachedPdf(native), false);
});
