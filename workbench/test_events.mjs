/* R213 事件人话化回归：不依赖浏览器，直接跑 static/events.js 的纯函数。
 *
 * 守的是「页面上不出现内部标识符」：时间线此前把 attempt_added、in_progress → blocked
 * 这类原始值直接显示，且每行左右两列渲染同一句话。
 * 跑法：node --test workbench/test_events.mjs
 */
import assert from "node:assert";
import { test } from "node:test";

import { agentStatusLabel, candLabel, caseStatusLabel, evDetail, evKindLabel, evLabel, outcomeLabel,
  evidenceKindLabel, submissionLabel, sourceLabel, difficultyLabel } from "./static/events.js";

test("every event kind the backend writes has a Chinese short name", () => {
  // 取自 case_manager.py / competition.py / achievements.py 实际写入的 kind
  const kinds = ["status_changed", "hypothesis_added", "attempt_added", "evidence_added",
    "candidate_added", "candidate_status_changed", "flag_scan", "artifact_added",
    "case_initialized", "competition_initialized", "challenge_registered",
    "challenge_updated", "challenge_removed", "case_reconciled", "cases_synced",
    "docs_written", "mode_changed", "scoring_updated", "team_added", "achievement_unlocked"];
  for (const k of kinds) {
    const label = evKindLabel(k);
    assert.ok(/[\u4e00-\u9fff]/.test(label), `${k} → ${label}`);
    assert.ok(!label.includes("_"), `${k} → ${label}`);
  }
});

test("unknown kinds degrade to spaced words instead of throwing", () => {
  assert.equal(evKindLabel("something_brand_new"), "something brand new");
  assert.equal(evKindLabel(""), "?");
  assert.equal(evKindLabel(undefined), "?");
});

test("timeline detail carries only the specifics, with statuses translated", () => {
  const d = (kind, detail) => evDetail({ kind, detail });
  assert.equal(d("hypothesis_added", { hypothesis_id: "H0001" }), "H0001");
  assert.equal(d("attempt_added", { attempt_id: "A0002", outcome: "success", hypothesis_id: "H0001" }),
    "A0002 · 成功 · 验证 H0001");
  assert.equal(d("candidate_status_changed", { candidate_id: "C0001", old: "unverified", new: "validated" }),
    "C0001：待校验 → 可提交");
  assert.equal(d("candidate_status_changed", { candidate_id: "C0001", old: "validated", new: "validated" }),
    "C0001：保持 可提交");
  assert.equal(d("status_changed", { old: "in_progress", new: "blocked", reason: "人工部署" }),
    "进行中 → 已阻塞（人工部署）");
  assert.equal(d("status_changed", { old: "solved", new: "solved" }), "保持 已解出");
  assert.equal(d("artifact_added", { name: "recon.png", artifact_id: "A0002" }), "recon.png · A0002");
  assert.equal(d("challenge_registered", { name: "Web加固", slug: "web_harden" }), "Web加固");
  assert.equal(d("case_reconciled", { from: "solved", to: "submitted", reason: "平台已解" }),
    "已解出 → 已提交（平台已解）");
  assert.equal(d("flag_scan", { candidate_count: 2 }), "新增 2 个候选");
});

test("full sentence = who + kind + specifics; string details and handoff keep working", () => {
  assert.equal(evLabel({ kind: "hypothesis_added", detail: { agent: "AI1", hypothesis_id: "H0002" } }),
    "[AI1] 新假设 H0002");
  assert.equal(evLabel({ kind: "artifact_added", detail: "plain string" }), "新附件 plain string");
  assert.equal(evLabel({ kind: "handoff", detail: { summary: "RSA 小私钥已验证" } }), "交接 RSA 小私钥已验证");
  assert.equal(evLabel({ kind: "flag_scan", detail: {} }), "扫描 flag");
});

test("status / candidate / outcome / agent vocabularies", () => {
  assert.equal(caseStatusLabel("in_progress"), "进行中");
  assert.equal(caseStatusLabel("submitted"), "已提交");
  assert.equal(caseStatusLabel("no_case"), "未建 case");
  assert.equal(candLabel("unverified"), "待校验");
  assert.equal(candLabel("accepted"), "已接受");
  assert.equal(outcomeLabel("partial"), "部分成功");
  assert.equal(agentStatusLabel("offline"), "离线");
  assert.equal(agentStatusLabel("working"), "解题中");
  assert.equal(agentStatusLabel("who-knows"), "who-knows");
});

/* R214：题目工作区五个子页签、Flag 审核页、排行榜此前都直接显示内部标识符 */
test("R214 evidence kinds, submission outcomes and the default source are translated", () => {
  assert.equal(evidenceKindLabel("observation"), "观察");
  assert.equal(evidenceKindLabel("breakthrough"), "⚡ 突破");
  assert.equal(evidenceKindLabel("whatever"), "whatever");
  assert.equal(evidenceKindLabel(undefined), "");
  assert.equal(submissionLabel("accepted"), "✅ 已接受");
  assert.equal(submissionLabel("rejected"), "❌ 被拒绝");
  assert.equal(submissionLabel("unknown"), "结果未知");
  assert.equal(submissionLabel(""), "?");
  assert.equal(sourceLabel("manual"), "手动登记");
  assert.equal(sourceLabel("flag.txt"), "flag.txt");
});

test("R214 events without a detail payload show only the event name (pipeline cards said 保持 ?)", () => {
  // 题目摘要的 last_event 只带 kind + time
  assert.equal(evLabel({ kind: "status_changed", time: "2026-11-10T02:29:40Z" }), "状态变更");
  assert.equal(evDetail({ kind: "candidate_status_changed", detail: {} }), "");
  assert.equal(evDetail({ kind: "candidate_status_changed", detail: { candidate_id: "C0001" } }), "C0001");
  assert.equal(evDetail({ kind: "hypothesis_added" }), "");
  assert.ok(!evLabel({ kind: "status_changed", time: "x" }).includes("?"));
});

test("R214 events appended from the ops page are named and show their text", () => {
  for (const k of ["manual_note", "manual_milestone", "manual_blocker", "manual_decision"]) {
    assert.ok(/[\u4e00-\u9fff]/.test(evKindLabel(k)) && !evKindLabel(k).includes("_"), k);
  }
  assert.equal(evLabel({ kind: "manual_note", detail: { text: "平台开赛延后一小时" } }),
    "手动备注 平台开赛延后一小时");
});

test("R215 difficulty words from the platform are translated; anything else passes through", () => {
  // 题目卡此前是「已解出  Hard」——整页中文里夹一个英文词
  assert.equal(difficultyLabel("Easy"), "简单");
  assert.equal(difficultyLabel("Medium"), "中等");
  assert.equal(difficultyLabel("Hard"), "困难");
  assert.equal(difficultyLabel(" hard "), "困难");
  // 自己填的星级 / 中文难度不是英文词，原样显示
  assert.equal(difficultyLabel("★☆☆☆☆"), "★☆☆☆☆");
  assert.equal(difficultyLabel("困难"), "困难");
  assert.equal(difficultyLabel(""), "");
  assert.equal(difficultyLabel(undefined), "");
});
