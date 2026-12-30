/* ---------------- 事件人话化（纯函数，不碰 DOM） ----------------
 * events.jsonl 里的 kind / 题目状态 / 候选状态 / 尝试结果都是内部标识符
 * （attempt_added、in_progress、unverified…），页面上不该原样出现。
 * 时间线、流程看板、AI 看板共用这一份译表；没登记的新 kind 退化为下划线转空格。
 */
const KIND_LABEL = {
  competition_initialized: "初始化比赛", case_initialized: "初始化题目",
  challenge_registered: "注册题目", challenge_updated: "更新题目", challenge_removed: "移除题目",
  case_reconciled: "状态对账", cases_synced: "同步题目目录",
  status_changed: "状态变更", hypothesis_added: "新假设", attempt_added: "新尝试",
  evidence_added: "新证据", candidate_added: "新候选", candidate_status_changed: "候选状态",
  flag_scan: "扫描 flag", artifact_added: "新附件", docs_written: "写文档",
  docs_path_set: "设置文档目录", mode_changed: "切换模式", scoring_updated: "调整计分",
  team_added: "新增队伍", achievement_unlocked: "解锁成就", handoff: "交接",
  // 「运维操作 → 追加比赛事件」写入的类型
  manual_note: "手动备注", manual_milestone: "手动里程碑", manual_blocker: "手动阻塞", manual_decision: "手动决策",
};

const STATUS_LABEL = {
  new: "待开始", triaged: "已分诊", in_progress: "进行中", blocked: "已阻塞",
  candidate_found: "有候选", solved: "已解出", submitted: "已提交", closed: "已关闭",
  abandoned: "已放弃", invalid: "无效", no_case: "未建 case",
  proposed: "待验证", running: "验证中", supported: "已支持", rejected: "已否定", parked: "已搁置",
  accepted: "已接受",
};
const CAND_LABEL = { unverified: "待校验", validated: "可提交", submitted: "已提交",
  accepted: "已接受", rejected: "已驳回" };
const OUTCOME_LABEL = { success: "成功", failure: "失败", partial: "部分成功", error: "出错" };

/** 事件类型的短名（筛选按钮、时间线「类型」列）。 */
export function evKindLabel(kind) {
  return KIND_LABEL[kind] || String(kind || "?").replace(/_/g, " ");
}

/** 题目 / 假设状态的中文；候选状态请用 candLabel。 */
export function caseStatusLabel(s) {
  return STATUS_LABEL[s] || s || "?";
}

export function candLabel(s) {
  return CAND_LABEL[s] || s || "?";
}

const AGENT_STATUS_LABEL = { offline: "离线", idle: "空闲", working: "解题中", thinking: "思考中" };

/** Agent 心跳状态（名册 / 连接监控）。 */
export function agentStatusLabel(s) {
  return AGENT_STATUS_LABEL[s] || s || "";
}

export function outcomeLabel(s) {
  return OUTCOME_LABEL[s] || s || "";
}

const EVIDENCE_LABEL = { observation: "观察", inference: "推断", confirmation: "确认",
  warning: "警告", breakthrough: "⚡ 突破" };
const SUBMISSION_LABEL = { accepted: "✅ 已接受", submitted: "已提交", rejected: "❌ 被拒绝",
  unknown: "结果未知", error: "出错", retryable: "可重试", dry_run: "演练" };
/** 候选 / 证据的来源字段是自由文本，只有这个默认值是程序写进去的英文。 */
const SOURCE_LABEL = { manual: "手动登记" };

/** 证据类型（证据页签的类型列与登记表单）。 */
export function evidenceKindLabel(s) {
  return EVIDENCE_LABEL[s] || s || "";
}

/** 平台提交结果（submitter.py 写入 submissions.jsonl 的 outcome）。 */
export function submissionLabel(s) {
  return SUBMISSION_LABEL[s] || s || "?";
}

export function sourceLabel(s) {
  const v = String(s || "");
  return SOURCE_LABEL[v] || v;
}

/* 平台 / 抓题脚本写进来的难度是英文自由文本（Easy / Medium / Hard…）。页面上其余文字都是中文，
   题目卡上「已解出  Hard」很扎眼；认得的译出来，认得的原样显示。 */
const DIFFICULTY_LABEL = { easy: "简单", "very easy": "非常简单", beginner: "入门", medium: "中等",
  "normal": "中等", intermediate: "中等", hard: "困难", "very hard": "非常困难", expert: "专家",
  insane: "地狱", extreme: "极限" };

/** 题目难度（competition.json 的 difficulty 字段）。 */
export function difficultyLabel(s) {
  const v = String(s || "").trim();
  return DIFFICULTY_LABEL[v.toLowerCase()] || v;
}

function who(d) {
  return d.agent ? `[${d.agent}] ` : "";
}

function detailOf(e) {
  return (typeof e.detail === "string" ? { raw: e.detail } : e.detail) || {};
}

/** 事件详情里「具体的对象」：只有 ID / 状态对 / 文件名，不带事件名。
 *  时间线左列已经是事件名，右列再写一遍「新假设 H0001」就是重复。 */
export function evDetail(e) {
  const d = detailOf(e);
  if (typeof e.detail === "string") return e.detail;   // 老事件 / handoff 的 detail 是纯文本
  switch (e.kind) {
    case "status_changed": {
      // 题目摘要里的 last_event 只带事件名不带详情（详情里可能有 flag）：只返回事件名，别算出「保持 ？」
      if (d.old === undefined && d.new === undefined) return "";
      const from = caseStatusLabel(d.old), to = caseStatusLabel(d.new);
      return `${from === to ? `保持 ${to}` : `${from} → ${to}`}${d.reason ? "（" + d.reason + "）" : ""}`;
    }
    case "attempt_added":
      return [d.attempt_id, d.outcome ? outcomeLabel(d.outcome) : "",
        d.hypothesis_id ? "验证 " + d.hypothesis_id : ""].filter(Boolean).join(" · ");
    case "hypothesis_added": return d.title ? `${d.hypothesis_id || ""} ${d.title}`.trim() : (d.hypothesis_id || "");
    case "evidence_added": return d.evidence_id || "";
    case "candidate_added": return d.candidate_id || "";
    case "candidate_status_changed": {
      if (d.old === undefined && d.new === undefined) return d.candidate_id || "";
      const from = candLabel(d.old), to = candLabel(d.new);
      return `${d.candidate_id || ""}：${from === to ? "保持 " + to : from + " → " + to}`;
    }
    case "flag_scan": return d.candidate_count != null ? `新增 ${d.candidate_count} 个候选` : "";
    case "case_initialized": return [d.slug, d.category].filter(Boolean).join(" · ");
    case "competition_initialized": return d.name || "";
    case "challenge_registered": return d.name || d.slug || "";
    case "challenge_updated": case "challenge_removed": return d.slug || "";
    case "case_reconciled": return `${caseStatusLabel(d.from)} → ${caseStatusLabel(d.to)}${d.reason ? "（" + d.reason + "）" : ""}`;
    case "handoff": return d.summary ? String(d.summary).slice(0, 120) : "";
    case "artifact_added": return [d.name, d.artifact_id].filter(Boolean).join(" · ");
    case "docs_written": return d.path || d.name || "";
    case "manual_note": case "manual_milestone": case "manual_blocker": case "manual_decision":
      return d.text || "";   // 工作台写入时把纯文本包成 {text}
    case "team_added": return d.name || d.team_id || "";
    case "achievement_unlocked": return d.name || d.id || "";
    default: return typeof e.detail === "string" ? e.detail : "";
  }
}

/** 整句（流程看板卡片、导出 MD、题目页最近动态）：「谁 + 事件名 + 具体对象」。 */
export function evLabel(e) {
  const detail = evDetail(e);
  const head = `${who(detailOf(e))}${evKindLabel(e.kind)}`;
  return detail ? `${head} ${detail}` : head;
}
