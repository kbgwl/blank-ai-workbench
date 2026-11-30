// Copy PDF.js's worker into public/ so both `next dev` and static export can
// serve it from the same origin. The file is generated, not committed.
import { copyFileSync, existsSync, mkdirSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const webRoot = path.resolve(here, "..");
const source = path.join(webRoot, "node_modules", "pdfjs-dist", "build", "pdf.worker.min.mjs");
const publicDir = path.join(webRoot, "public");
const target = path.join(publicDir, "pdf.worker.min.mjs");

if (!existsSync(source)) {
  console.error("[pdfjs] 找不到 pdfjs-dist worker，请先执行 pnpm install");
  process.exit(1);
}
mkdirSync(publicDir, { recursive: true });
copyFileSync(source, target);
console.log(`[pdfjs] worker -> ${path.relative(webRoot, target)}`);
