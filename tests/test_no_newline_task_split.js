// 单元测试：验证插件彻底移除「按换行符将同一任务/图片拆分为多个任务」功能
// 运行：node tests/test_no_newline_task_split.js
"use strict";
const fs = require("fs");
const path = require("path");
const assert = require("assert");

const src = fs.readFileSync(path.join(__dirname, "..", "extension", "injects", "ui.js"), "utf8");

function extractBlock(startMarker, endMarker) {
  const s = src.indexOf(startMarker);
  const e = src.indexOf(endMarker, s);
  assert.ok(s !== -1 && e !== -1 && e > s, `未能定位代码段: ${startMarker} -> ${endMarker}`);
  return src.slice(s, e);
}

const getEntriesCode = extractBlock(
  "  // 严禁按换行符拆分多任务",
  "  // 找出「有本地路径但当前 Flow 项目尚未确认上传该本地文件」"
);
const splitLinesCode = extractBlock(
  "  // 已废除按换行符拆分多任务功能",
  "  function calculateDuration("
);

const sandbox = new Function(`
  ${splitLinesCode}
  ${getEntriesCode}
  return { splitTextToLines, getTaskPromptEntries };
`)();

const multilinePrompt = "第一行：人物站在讲台前说话\n第二行：缓慢推镜至特写\n\n第三行：用户输入补充描述";

// 1) getTaskPromptEntries 即使 single_prompt=false 或未传，也必须始终返回 1 条完整提示词
const e1 = sandbox.getTaskPromptEntries({ text: multilinePrompt, single_prompt: false });
assert.strictEqual(e1.length, 1, "single_prompt=false 时也不应按换行拆分成多任务");
assert.strictEqual(e1[0], multilinePrompt);

const e2 = sandbox.getTaskPromptEntries({ text: multilinePrompt });
assert.strictEqual(e2.length, 1, "未传 single_prompt 时也不应按换行拆分成多任务");
assert.strictEqual(e2[0], multilinePrompt);

// 空白文本仍返回空数组
assert.strictEqual(sandbox.getTaskPromptEntries({ text: "   \n  \n " }).length, 0);

// 2) splitTextToLines 兼容函数也不再按换行拆分
const s1 = sandbox.splitTextToLines(multilinePrompt);
assert.strictEqual(s1.length, 1, "splitTextToLines 不应再按换行符拆分");
assert.strictEqual(s1[0], multilinePrompt);

// 3) 校验 ui.js 源码中已清理导入拆分与表头/占位文案
assert.ok(src.includes("const singlePromptFlag = true;"), "importTaskList 必须固定 singlePromptFlag = true");
assert.ok(src.includes("const linesCount = 1;"), "importTaskList 必须固定 linesCount = 1");
assert.ok(!src.includes("提示词文本 (分行分割)"), "表头不应再显示 (分行分割)");
assert.ok(!src.includes('placeholder = "分行输入提示词..."'), "输入框占位符不应再提示分行输入");

console.log("✅ ALL no-newline-task-split JS tests passed!");
