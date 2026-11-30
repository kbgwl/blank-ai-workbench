// 权限档位文案必须与后端真实行为一致。
//
// v6 起完全访问在工作区内自动读写、跑测试、装依赖；删除、git push、部署、
// 数据库迁移、不可逆命令与工作区外写/删仍然逐条确认。文案承诺与后端判定一旦
// 分叉，用户就会觉得「授权失效了」。这里把两处内联文案钉住：既要说清装依赖
// 不再逐条问，也要如实列出仍然会确认的高危项。

import { readFileSync } from "node:fs";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import assert from "node:assert/strict";

const here = dirname(fileURLToPath(import.meta.url));
const composer = readFileSync(join(here, "composer.tsx"), "utf-8");

test("完全访问档说明装依赖自动执行", () => {
  const bypassDesc = composer.match(/label: "完全访问",[\s\S]*?description: "([^"]*)"/);
  assert.ok(bypassDesc, "找不到完全访问档的 description");
  assert.ok(bypassDesc[1].includes("装依赖"), `描述里应写清装依赖自动：${bypassDesc[1]}`);
  assert.ok(!composer.includes("首次装依赖会问一次"), "装依赖已不再逐条确认");
});

test("完全访问档警示列出真实仍会确认的高危项", () => {
  const warning = composer.match(/label: "完全访问",[\s\S]*?warning: "([^"]*)"/);
  assert.ok(warning, "找不到完全访问档的 warning");
  for (const item of ["删除", "git push", "部署", "数据库迁移"]) {
    assert.ok(warning[1].includes(item), `警示里应该列出「${item}」：${warning[1]}`);
  }
  assert.match(warning[1], /不可逆命令/);
});

test("完全访问档说明批准一次后本会话同类不再逐条问", () => {
  const warning = composer.match(/label: "完全访问",[\s\S]*?warning: "([^"]*)"/);
  assert.ok(warning, "找不到完全访问档的 warning");
  assert.match(warning[1], /本会话同类不再逐条问/);
  assert.match(warning[1], /过期/);
});

test("发送栏常驻提示同步说明装依赖自动、其余高危仍确认", () => {
  // 选项说明默认收起，用户看到的是输入框下方那行常驻提示；它必须和判定同步，
  // 否则用户会以为完全访问下装包还要逐条点。
  assert.match(composer, /工作区内自动读写、跑测试、装依赖/);
  assert.match(composer, /删除、推送、部署、迁移和不可逆命令仍会各问一次/);
  assert.ok(!composer.includes("首次装依赖、内联脚本"), "内联脚本已按普通命令自动执行");
});

test("完全访问：跨盘只读自动，写删逐次确认", () => {
  assert.match(composer, /工作区外只读盘点自动放行/);
  assert.match(composer, /写\/删工作区外路径会逐次弹确认/);
  assert.match(composer, /不会自动清理/);
});

test("纯聊天说明单个目录只覆盖该目录", () => {
  assert.match(composer, /单个目录只覆盖该目录/);
  assert.match(composer, /盘根/);
});
