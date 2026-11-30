"use client";

import type { FileContent, PreviewResult } from "../projects/api";
import { MarkdownView } from "./markdown-view";
import { delimiterFor, formatJson, parseDelimited, previewKind } from "./preview";
import { PdfPreview } from "./pdf-view";
import {
  isDownloadOnly,
  isVisualPreview,
  previewHeadline,
  previewRendererLabel,
  previewUsesCachedPdf,
  previewWarningMessages,
} from "./preview-result";

type FilePreviewProps = {
  path: string;
  content: FileContent;
  files?: readonly string[];
  /** 页面级预览需要用项目上下文读取 PDF 字节。 */
  projectId?: string;
  onFileClick?: (path: string) => void;
  /** 下载未修改的原文件；拿不到项目上下文时不传，按钮自动隐藏。 */
  onDownload?: () => void;
  /** 下载失败时由面板传入；空串表示没有错误。 */
  downloadError?: string;
  /** PPTX 正在后台生成页面预览；内容预览仍然可用。 */
  upgrading?: boolean;
};

/**
 * 文件预览：按扩展名选渲染器。
 *
 * v6 起先看后端给的 `preview_result`：它说这份文件是原生渲染、转换渲染、
 * 结构化内容还是只能下载。结构化预览必须显示“版式有限”，不能把文本抽取
 * 伪装成原版式；渲染器缺失时只给下载入口，不编一个看起来正常的假预览。
 *
 * HTML 只用最严格的 sandbox（`sandbox=""`）：脚本不执行、表单不能提交、不能访问
 * 父页面存储。这是刻意的——产物是模型写的，预览区不该替它执行代码。相对路径的
 * CSS/JS/图片也不会加载（srcDoc 没有文档基地址），需要完整页面时走多文件应用预览。
 */
export function FilePreview({
  path,
  content,
  files,
  projectId,
  onFileClick,
  onDownload,
  downloadError,
  upgrading,
}: FilePreviewProps) {
  const result = content.preview_result;
  const header = result ? (
    <PreviewBar
      result={result}
      onDownload={onDownload}
      downloadError={downloadError}
      upgrading={upgrading}
      visual={isVisualPreview(result)}
    />
  ) : null;

  if (result && isDownloadOnly(result)) {
    return (
      <div className="flex h-full flex-col bg-transparent">
        {header}
        <DownloadBody onDownload={onDownload} reason="当前没有可用的页面渲染器。" />
      </div>
    );
  }

  if (result && isVisualPreview(result)) {
    if (projectId && (result.renderer === "pdfjs" || previewUsesCachedPdf(result))) {
      return (
        <div className="flex h-full flex-col bg-transparent">
          {header}
          <PdfPreview
            projectId={projectId}
            path={path}
            result={result}
            title={result.file_name || path}
            onDownload={onDownload}
          />
        </div>
      );
    }
    const pages = result.pages?.length ?? 0;
    return (
      <div className="flex h-full flex-col bg-transparent">
        {header}
        <DownloadBody
          onDownload={onDownload}
          reason={pages > 0 ? `已生成 ${pages} 页页面资源，但当前没有可用的 PDF 查看器。` : "页面渲染器尚未接入。"}
        />
      </div>
    );
  }

  if (content.html) {
    return (
      <div className="flex h-full flex-col bg-transparent">
        {header}
        <iframe
          title={`预览 ${path}`}
          sandbox=""
          referrerPolicy="no-referrer"
          srcDoc={content.html}
          className="min-h-0 flex-1 border-0 bg-white"
        />
      </div>
    );
  }

  if (content.binary) {
    return (
      <div className="flex h-full flex-col bg-transparent">
        {header}
        <DownloadBody onDownload={onDownload} reason="二进制文件，当前没有可用的页面渲染器。" />
      </div>
    );
  }

  if (!content.content) {
    return (
      <div className="flex h-full flex-col bg-transparent">
        {header}
        <div className="grid min-h-0 flex-1 place-items-center bg-transparent px-4 text-center">
          <p className="text-[11px] leading-relaxed text-faint">空文件，没有可预览的内容。</p>
        </div>
      </div>
    );
  }

  const kind = previewKind(path);
  return (
    <div className="flex h-full flex-col bg-transparent">
      {header}
      {content.preview === "office" && !result && (
        <div className="shrink-0 border-b border-line bg-surface-2 px-3 py-2 text-[11px] leading-relaxed text-faint">
          {content.message || "文档文本预览：样式与图表已简化。"}
        </div>
      )}
      {content.truncated && content.preview !== "office" && !result && (
        <div className="shrink-0 border-b border-line bg-surface-2 px-3 py-2 text-[11px] leading-relaxed text-faint">
          文件较大，预览仅显示前一部分；完整内容请用只读工具读取。
        </div>
      )}
      <div className="min-h-0 flex-1">{renderBody(kind, path, content.content, files, onFileClick)}</div>
    </div>
  );
}

function PreviewBar({
  result,
  onDownload,
  downloadError,
  upgrading,
  visual,
}: {
  result: PreviewResult;
  onDownload?: () => void;
  downloadError?: string;
  upgrading?: boolean;
  visual?: boolean;
}) {
  const renderer = previewRendererLabel(result);
  const warnings = previewWarningMessages(result);
  const badge =
    result.renderer === "powerpoint_com"
      ? "PowerPoint 高保真"
      : result.renderer === "word_com"
        ? "Word 高保真"
        : result.renderer === "excel_com"
          ? "Excel 高保真"
          : result.renderer === "pdfjs"
            ? "PDF 高保真"
            : previewHeadline(result);

  if (visual) {
    return (
      <div className="shrink-0 border-b border-line bg-surface-2/70">
        <div className="flex items-center gap-2 px-3 py-1.5 text-[11px]">
          <span className="min-w-0 truncate font-medium text-text" title={result.file_name}>
            {result.file_name}
          </span>
          <span
            className="shrink-0 rounded bg-surface-3 px-1.5 py-0.5 text-[10px] text-muted"
            title={renderer || badge}
          >
            {badge}
          </span>
          {warnings.length > 0 && (
            <span
              className="shrink-0 cursor-help text-warn"
              title={warnings.join("\n")}
              aria-label={warnings.join("；")}
            >
              ⚠
            </span>
          )}
          {upgrading && <span className="shrink-0 text-brand">正在生成页面预览…</span>}
          {onDownload && (
            <button
              type="button"
              onClick={onDownload}
              className="ml-auto shrink-0 rounded-md border border-line px-2 py-0.5 text-[11px] text-muted transition-colors hover:border-line-strong hover:text-text"
            >
              下载
            </button>
          )}
        </div>
        {downloadError && (
          <p className="border-t border-line/60 bg-danger/[0.05] px-3 py-1.5 text-[11px] leading-relaxed text-danger">
            下载失败：{downloadError}
          </p>
        )}
      </div>
    );
  }

  return (
    <div className="shrink-0 border-b border-line bg-surface-2/70">
      <div className="flex items-center gap-2 px-3 py-1.5 text-[11px]">
        <span className="font-medium text-muted">{previewHeadline(result)}</span>
        {renderer && <span className="truncate text-faint">{renderer}</span>}
        {upgrading && <span className="shrink-0 text-brand">正在生成页面预览…</span>}
        {onDownload && (
          <button
            type="button"
            onClick={onDownload}
            className="ml-auto shrink-0 rounded-md border border-line px-2 py-0.5 text-[11px] text-muted transition-colors hover:border-line-strong hover:text-text"
          >
            下载原文件
          </button>
        )}
      </div>
      {warnings.length > 0 && (
        <ul className="space-y-0.5 border-t border-line/60 px-3 py-1.5 text-[11px] leading-relaxed text-warn">
          {warnings.map((message, index) => (
            <li key={`${index}-${message}`}>{message}</li>
          ))}
        </ul>
      )}
      {downloadError && (
        <p className="border-t border-line/60 bg-danger/[0.05] px-3 py-1.5 text-[11px] leading-relaxed text-danger">
          下载失败：{downloadError}
        </p>
      )}
    </div>
  );
}

function DownloadBody({ onDownload, reason }: { onDownload?: () => void; reason: string }) {
  return (
    <div className="grid min-h-0 flex-1 place-items-center bg-transparent px-4 text-center">
      <div>
        <p className="text-[12px] leading-relaxed text-muted">{reason}</p>
        <p className="mt-1 text-[11px] leading-relaxed text-faint">原文件未被修改；下载后可用本地应用查看完整版式。</p>
        {onDownload && (
          <button
            type="button"
            onClick={onDownload}
            className="mt-3 rounded-md border border-line px-2.5 py-1 text-[12px] text-muted transition-colors hover:border-line-strong hover:text-text"
          >
            下载原文件
          </button>
        )}
      </div>
    </div>
  );
}

function renderBody(
  kind: ReturnType<typeof previewKind>,
  path: string,
  text: string,
  files?: readonly string[],
  onFileClick?: (path: string) => void,
) {
  if (kind === "html") {
    return (
      <div className="flex h-full flex-col">
        <div className="shrink-0 border-b border-line bg-warn/[0.08] px-3 py-2 text-[11px] leading-relaxed text-warn">
          静态预览：脚本不会执行，相对路径的 CSS/JS/图片不会加载。需要完整交互请用多文件应用预览。
        </div>
        <iframe
          title={`预览 ${path}`}
          sandbox=""
          referrerPolicy="no-referrer"
          srcDoc={text}
          className="min-h-0 flex-1 border-0 bg-white"
        />
      </div>
    );
  }

  if (kind === "markdown") {
    return (
      <div className="h-full overflow-y-auto px-4 py-3">
        <MarkdownView text={text} files={files} onFileClick={onFileClick} />
      </div>
    );
  }

  if (kind === "json") {
    const formatted = formatJson(text);
    return (
      <div className="h-full overflow-y-auto">
        {!formatted.ok && (
          <div className="border-b border-line bg-warn/[0.08] px-3 py-2 text-[11px] leading-relaxed text-warn">
            JSON 解析失败：{formatted.error}；下面按原文显示。
          </div>
        )}
        <pre className="overflow-x-auto whitespace-pre px-4 py-3 font-mono text-[12px] leading-[1.7] text-muted">
          {formatted.ok ? formatted.text : text}
        </pre>
      </div>
    );
  }

  if (kind === "csv") {
    const table = parseDelimited(text, delimiterFor(path));
    if (table.rows.length === 0) {
      return (
        <div className="grid h-full place-items-center px-4 text-center">
          <p className="text-[11px] leading-relaxed text-faint">表格是空的。</p>
        </div>
      );
    }
    const [header, ...body] = table.rows;
    return (
      <div className="h-full overflow-auto p-3">
        {table.truncated && (
          <p className="mb-2 text-[11px] leading-relaxed text-faint">
            只显示前 {table.rows.length} 行、每行前 50 列。
          </p>
        )}
        <table className="border-collapse font-mono text-[11px]">
          <thead>
            <tr>
              {header.map((cell, index) => (
                <th
                  key={index}
                  className="sticky top-0 border border-line bg-surface-2 px-2 py-1 text-left font-medium text-text"
                >
                  {cell}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {body.map((row, rowIndex) => (
              <tr key={rowIndex}>
                {row.map((cell, cellIndex) => (
                  <td key={cellIndex} className="border border-line px-2 py-1 text-muted">
                    {cell}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }

  return (
    <pre className="h-full overflow-auto whitespace-pre px-4 py-3 font-mono text-[12px] leading-[1.7] text-muted">
      {text}
    </pre>
  );
}
