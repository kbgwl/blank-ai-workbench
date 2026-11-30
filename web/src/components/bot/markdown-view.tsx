"use client";

import { useState } from "react";
import { parseInline, parseMarkdown, safeLinkHref, type Inline } from "./markdown";
import { resolveTouchedPath } from "./turns";
import { HighlightedCode } from "./syntax";

type AnchorProps = {
  files?: readonly string[];
  onFileClick?: (path: string) => void;
};

function InlineView({ spans, files, onFileClick }: { spans: Inline[] } & AnchorProps) {
  return (
    <>
      {spans.map((span, index) => {
        if (span.kind === "code") {
          const path = files?.length && onFileClick ? resolveTouchedPath(span.text, files) : "";
          if (path && onFileClick) {
            const jump = onFileClick;
            return (
              <button
                key={index}
                type="button"
                onClick={() => jump(path)}
                title={`看 ${path} 这处改动`}
                className="rounded border border-line bg-surface-2 px-1 py-0.5 font-mono text-[13px] text-brand underline decoration-brand/25 decoration-dotted underline-offset-2 transition-colors hover:border-brand/40 hover:decoration-brand"
              >
                {span.text}
              </button>
            );
          }
          return (
            <code
              key={index}
              className="rounded border border-line bg-surface-2 px-1 py-0.5 font-mono text-[13px] text-text"
            >
              {span.text}
            </code>
          );
        }
        if (span.kind === "bold") {
          return (
            <strong key={index} className="font-semibold text-text">
              {span.text}
            </strong>
          );
        }
        if (span.kind === "link") {
          const href = safeLinkHref(span.href);
          if (!href) {
            // 不安全的链接不当链接渲染：javascript:/data:/file: 一点就执行。
            return (
              <span key={index} className="whitespace-pre-wrap">
                {span.text}
              </span>
            );
          }
          return (
            <a
              key={index}
              href={href}
              target="_blank"
              rel="noreferrer noopener"
              className="text-brand underline decoration-brand/30 underline-offset-2 hover:decoration-brand"
            >
              {span.text}
            </a>
          );
        }
        return (
          <span key={index} className="whitespace-pre-wrap">
            {span.text}
          </span>
        );
      })}
    </>
  );
}

function CodeBlock({ text, lang }: { text: string; lang: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="my-3 overflow-hidden rounded-lg border border-line">
      <div className="flex items-center justify-between border-b border-line bg-surface-2 px-2.5 py-1">
        <span className="font-mono text-[11px] tracking-wide text-faint uppercase">{lang || "text"}</span>
        <button
          type="button"
          onClick={() => {
            void navigator.clipboard?.writeText(text).then(() => {
              setCopied(true);
              setTimeout(() => setCopied(false), 1200);
            });
          }}
          className="rounded px-1.5 py-0.5 font-mono text-[11px] text-faint transition-colors hover:bg-surface-3 hover:text-text"
        >
          {copied ? "已复制" : "复制"}
        </button>
      </div>
      {lang && lang !== "plain" && lang !== "text" ? (
        <HighlightedCode text={text} lang={lang} />
      ) : (
        <pre className="max-h-96 overflow-auto bg-surface px-3 py-2.5">
          <code className="font-mono text-[13px] leading-relaxed text-text">{text}</code>
        </pre>
      )}
    </div>
  );
}

export function MarkdownView({ text, files, onFileClick }: { text: string } & AnchorProps) {
  const blocks = parseMarkdown(text);
  if (blocks.length === 0) return null;
  return (
    <div className="text-[14px] leading-[1.75] text-text">
      {blocks.map((block, index) => {
        if (block.kind === "code") return <CodeBlock key={index} text={block.text} lang={block.lang} />;
        if (block.kind === "heading") {
          // 文档预览要能看出层级：一级标题明显大于正文，二级次之。
          const size =
            block.level === 1
              ? "text-[19px] font-semibold tracking-[-0.01em]"
              : block.level === 2
                ? "text-[16px] font-semibold"
                : "text-[14px] font-semibold";
          const spacing = block.level === 1 ? "mt-5 mb-2" : "mt-4 mb-1.5";
          return (
            <p key={index} className={`${spacing} first:mt-0 ${size}`}>
              <InlineView spans={block.spans} files={files} onFileClick={onFileClick} />
            </p>
          );
        }
        if (block.kind === "list") {
          const Tag = block.ordered ? "ol" : "ul";
          return (
            <Tag
              key={index}
              className={`my-2 space-y-1 pl-5 ${block.ordered ? "list-decimal" : "list-disc"} marker:text-faint`}
            >
              {block.items.map((item, itemIndex) => (
                <li key={itemIndex} className="pl-0.5">
                  <InlineView spans={item} files={files} onFileClick={onFileClick} />
                </li>
              ))}
            </Tag>
          );
        }
        if (block.kind === "quote") {
          return (
            <blockquote key={index} className="my-2 border-l-2 border-line-strong pl-3 text-muted">
              <InlineView spans={block.spans} files={files} onFileClick={onFileClick} />
            </blockquote>
          );
        }
        if (block.kind === "table") {
          return (
            <div key={index} className="my-3 overflow-x-auto rounded-lg border border-line">
              <table className="w-full border-collapse text-[12px]">
                <thead>
                  <tr className="bg-surface-2">
                    {block.header.map((cell, cellIndex) => (
                      <th
                        key={cellIndex}
                        className="border-b border-line px-2.5 py-1.5 text-left font-semibold text-text"
                      >
                        <InlineView spans={cell} files={files} onFileClick={onFileClick} />
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {block.rows.map((row, rowIndex) => (
                    <tr key={rowIndex} className="even:bg-surface-2/40">
                      {row.map((cell, cellIndex) => (
                        <td
                          key={cellIndex}
                          className="border-b border-line/60 px-2.5 py-1.5 align-top text-muted last:border-b-0"
                        >
                          <InlineView spans={cell} files={files} onFileClick={onFileClick} />
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
        }
        if (block.kind === "hr") {
          return <hr key={index} className="my-4 border-line" />;
        }
        return (
          <p key={index} className="my-2 first:mt-0 last:mb-0">
            <InlineView spans={block.spans} files={files} onFileClick={onFileClick} />
          </p>
        );
      })}
    </div>
  );
}

export function PlainText({ text, className = "" }: { text: string; className?: string }) {
  return <span className={`whitespace-pre-wrap ${className}`}>{text}</span>;
}

export { parseInline };