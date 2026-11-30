"use client";

import { useEffect, useRef, useState } from "react";
import type { PDFDocumentLoadingTask, PDFDocumentProxy, RenderTask } from "pdfjs-dist";
import { errorMessage, fetchFileRaw, fetchPreviewDocument, type PreviewResult } from "../projects/api";
import { previewDocumentId } from "./preview-result";

let pdfjsPromise: Promise<typeof import("pdfjs-dist")> | null = null;

function loadPdfjs() {
  if (!pdfjsPromise) {
    pdfjsPromise = import("pdfjs-dist").then((module) => {
      // worker 由 scripts/prepare-pdfjs.mjs 复制到 public/，不依赖 CDN。
      module.GlobalWorkerOptions.workerSrc = "/pdf.worker.min.mjs";
      return module;
    });
  }
  return pdfjsPromise;
}

/**
 * PDF 页面查看器。
 *
 * 只负责“把字节渲染成页面”：PDF 是原始产物时走 /file/raw，PPTX 转换时走
 * 缓存 PDF。页面由 PDF.js 在浏览器里逐页画到 canvas，后端不生成大图。
 */
export function PdfPreview({
  projectId,
  path,
  result,
  title,
  onDownload,
}: {
  projectId?: string;
  path: string;
  result: PreviewResult;
  title: string;
  onDownload?: () => void;
}) {
  const [bytes, setBytes] = useState<ArrayBuffer | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!projectId) return;
    let alive = true;
    const previewId = previewDocumentId(result);
    const load = previewId
      ? fetchPreviewDocument(projectId, previewId)
      : fetchFileRaw(projectId, path).then((blob) => blob.arrayBuffer());
    load
      .then((data) => {
        if (alive) {
          setBytes(data);
          setError("");
        }
      })
      .catch((cause: unknown) => {
        if (alive) setError(errorMessage(cause));
      });
    return () => {
      alive = false;
    };
  }, [projectId, path, result, attempt]);

  if (!projectId) {
    return (
      <div className="grid min-h-0 flex-1 place-items-center px-4 text-center">
        <p className="text-[12px] leading-relaxed text-danger">当前没有项目上下文，无法读取预览文档。</p>
      </div>
    );
  }

  if (error) {
    return (
      <div className="grid min-h-0 flex-1 place-items-center px-4 text-center">
        <div>
          <p className="text-[12px] leading-relaxed text-danger">页面预览读取失败：{error}</p>
          <div className="mt-3 flex items-center justify-center gap-2">
            <button
              type="button"
              onClick={() => setAttempt((value) => value + 1)}
              className="rounded-md border border-line px-2.5 py-1 text-[12px] text-muted transition-colors hover:border-line-strong hover:text-text"
            >
              重试
            </button>
            {onDownload && (
              <button
                type="button"
                onClick={onDownload}
                className="rounded-md border border-line px-2.5 py-1 text-[12px] text-muted transition-colors hover:border-line-strong hover:text-text"
              >
                下载原文件
              </button>
            )}
          </div>
        </div>
      </div>
    );
  }

  if (!bytes) {
    return (
      <div className="grid min-h-0 flex-1 place-items-center">
        <div className="text-center">
          <div className="mx-auto size-7 animate-spin rounded-full border-2 border-line border-t-brand" />
          <p className="mt-3 text-[11px] text-faint">正在加载页面…</p>
        </div>
      </div>
    );
  }

  return <PdfDocument key={`${result.document_url || path}:${attempt}`} data={bytes} title={title} />;
}

function PdfDocument({ data, title }: { data: ArrayBuffer; title: string }) {
  const [doc, setDoc] = useState<PDFDocumentProxy | null>(null);
  const [pageCount, setPageCount] = useState(0);
  const [page, setPage] = useState(1);
  const [fitMode, setFitMode] = useState<"width" | "height">("width");
  const [containerWidth, setContainerWidth] = useState(0);
  const [containerHeight, setContainerHeight] = useState(0);
  const [thumbsOpen, setThumbsOpen] = useState(true);
  const [error, setError] = useState("");
  const [fullscreen, setFullscreen] = useState(false);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const hostRef = useRef<HTMLDivElement>(null);
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let cancelled = false;
    let loadingTask: PDFDocumentLoadingTask | null = null;
    loadPdfjs()
      .then((pdfjs) => {
        loadingTask = pdfjs.getDocument({ data: data.slice(0) });
        return loadingTask.promise;
      })
      .then((next) => {
        if (cancelled) return;
        setDoc(next);
        setPageCount(next.numPages);
        setPage(1);
        setError("");
      })
      .catch((cause: unknown) => {
        if (!cancelled) setError(errorMessage(cause));
      });
    return () => {
      cancelled = true;
      void loadingTask?.destroy();
    };
  }, [data]);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const observer = new ResizeObserver((entries) => {
      setContainerWidth(entries[0]?.contentRect.width ?? 0);
      setContainerHeight(entries[0]?.contentRect.height ?? 0);
    });
    observer.observe(host);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const onChange = () => setFullscreen(document.fullscreenElement === rootRef.current);
    document.addEventListener("fullscreenchange", onChange);
    return () => document.removeEventListener("fullscreenchange", onChange);
  }, []);

  const toggleFullscreen = async () => {
    const node = rootRef.current;
    if (!node) return;
    try {
      if (document.fullscreenElement) {
        await document.exitFullscreen();
      } else {
        await node.requestFullscreen();
      }
    } catch {
      // 浏览器/壳不允许全屏时保持原布局，不弹失败框。
    }
  };

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!doc || !canvas) return;
    let cancelled = false;
    let task: RenderTask | null = null;
    doc
      .getPage(page)
      .then((target) => {
        if (cancelled) return;
        const base = target.getViewport({ scale: 1 });
        const padding = 16;
        const widthScale =
          containerWidth > padding ? Math.max(120, containerWidth - padding) / base.width : 0;
        const heightScale =
          containerHeight > padding ? Math.max(120, containerHeight - padding) / base.height : 0;
        const effective =
          fitMode === "height" && heightScale > 0
            ? heightScale
            : widthScale > 0
              ? widthScale
              : 1;
        const viewport = target.getViewport({ scale: effective });
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        canvas.width = Math.max(1, Math.floor(viewport.width * dpr));
        canvas.height = Math.max(1, Math.floor(viewport.height * dpr));
        canvas.style.width = `${Math.floor(viewport.width)}px`;
        canvas.style.height = `${Math.floor(viewport.height)}px`;
        const context = canvas.getContext("2d");
        if (!context) return;
        task = target.render({
          canvas,
          canvasContext: context,
          viewport,
          transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : undefined,
        });
        void task.promise.catch(() => undefined);
      })
      .catch((cause: unknown) => {
        if (!cancelled) setError(errorMessage(cause));
      });
    return () => {
      cancelled = true;
      try {
        task?.cancel();
      } catch {
        // 取消正在渲染的那一页不是错误
      }
    };
  }, [doc, page, fitMode, containerWidth, containerHeight]);

  const go = (next: number) => setPage(Math.min(Math.max(1, next), pageCount || 1));

  if (error) {
    return <p className="px-4 py-3 text-[12px] text-danger">PDF 页面渲染失败：{error}</p>;
  }

  return (
    <div ref={rootRef} aria-label={`${title} 页面预览`} className="flex h-full min-h-0 flex-col bg-surface">
      <div className="flex min-h-0 flex-1">
        {thumbsOpen && (
          <aside
            aria-label="幻灯片缩略图"
            className="w-[64px] shrink-0 overflow-y-auto border-r border-line/80 bg-surface-2/35 p-1"
          >
            <div className="space-y-1">
              {Array.from({ length: pageCount }, (_, index) => (
                <PdfThumb
                  key={index}
                  doc={doc}
                  page={index + 1}
                  active={page === index + 1}
                  onClick={() => setPage(index + 1)}
                />
              ))}
            </div>
          </aside>
        )}

        <div
          ref={hostRef}
          className="min-h-0 min-w-0 flex-1 overflow-auto bg-gradient-to-br from-[#f8f9fb] to-[#e7ebf1] p-2"
        >
          <canvas ref={canvasRef} className="mx-auto block bg-white shadow-[0_1px_10px_rgba(15,23,42,0.12)]" />
        </div>
      </div>

      <div className="flex shrink-0 items-center gap-1 border-t border-line bg-surface-2/60 px-2 py-1.5 text-[11px]">
        <button
          type="button"
          onClick={() => setThumbsOpen((value) => !value)}
          className={`rounded px-1.5 py-0.5 transition-colors hover:bg-surface-3 hover:text-text ${
            thumbsOpen ? "text-brand" : "text-muted"
          }`}
          title={thumbsOpen ? "收起缩略图" : "展开缩略图"}
          aria-pressed={thumbsOpen}
        >
          缩略图
        </button>
        <span className="mx-0.5 h-4 w-px bg-line" aria-hidden />
        <button
          type="button"
          onClick={() => go(page - 1)}
          disabled={page <= 1}
          className="rounded px-1.5 py-0.5 text-muted transition-colors hover:bg-surface-3 hover:text-text disabled:opacity-35"
          title="上一页"
          aria-label="上一页"
        >
          ‹
        </button>
        <span className="min-w-14 text-center font-mono text-faint">
          {page} / {pageCount || "…"}
        </span>
        <button
          type="button"
          onClick={() => go(page + 1)}
          disabled={page >= pageCount}
          className="rounded px-1.5 py-0.5 text-muted transition-colors hover:bg-surface-3 hover:text-text disabled:opacity-35"
          title="下一页"
          aria-label="下一页"
        >
          ›
        </button>
        <div className="ml-auto flex items-center gap-1">
          <button
            type="button"
            onClick={() => setFitMode("width")}
            className={`rounded px-1.5 py-0.5 transition-colors hover:bg-surface-3 hover:text-text ${
              fitMode === "width" ? "text-brand" : "text-muted"
            }`}
            title="页面放大到可用宽度"
          >
            适应宽度
          </button>
          <button
            type="button"
            onClick={() => setFitMode("height")}
            className={`rounded px-1.5 py-0.5 transition-colors hover:bg-surface-3 hover:text-text ${
              fitMode === "height" ? "text-brand" : "text-muted"
            }`}
            title="页面放大到可用高度"
          >
            适应高度
          </button>
          <button
            type="button"
            onClick={() => void toggleFullscreen()}
            className="rounded px-1.5 py-0.5 text-muted transition-colors hover:bg-surface-3 hover:text-text"
            title={fullscreen ? "退出全屏" : "全屏查看"}
          >
            全屏 <span aria-hidden>⛶</span>
          </button>
        </div>
      </div>
    </div>
  );
}

function PdfThumb({
  doc,
  page,
  active,
  onClick,
}: {
  doc: PDFDocumentProxy | null;
  page: number;
  active: boolean;
  onClick: () => void;
}) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    if (!doc) return;
    let cancelled = false;
    doc
      .getPage(page)
      .then((target) => {
        if (cancelled || !ref.current) return;
        const viewport = target.getViewport({ scale: 0.16 });
        const canvas = ref.current;
        canvas.width = Math.max(1, Math.floor(viewport.width));
        canvas.height = Math.max(1, Math.floor(viewport.height));
        const context = canvas.getContext("2d");
        if (!context) return;
        target.render({ canvas, canvasContext: context, viewport }).promise.catch(() => undefined);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [doc, page]);
  return (
    <button
      type="button"
      onClick={onClick}
      className={`relative flex w-full items-center justify-center overflow-hidden rounded border bg-white p-0.5 transition-colors ${
        active ? "border-brand ring-1 ring-brand/30" : "border-line hover:border-line-strong"
      }`}
      title={`第 ${page} 页`}
    >
      <canvas ref={ref} className="block h-auto w-full" />
      <span className="absolute left-1 top-1 rounded bg-black/55 px-1 font-mono text-[9px] leading-[14px] text-white">
        {page}
      </span>
    </button>
  );
}
