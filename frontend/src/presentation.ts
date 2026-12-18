/** Display names only. Unknown kernel statuses must remain visible verbatim. */
export const evidenceLabels: Record<string, string> = {
  verified: '已核验',
  attributed: '已归因',
  partial: '部分核验',
  unverified: '未核验',
  contradicted: '证据矛盾',
  abstained: '未作判断',
};

import type { ApprovalChoice } from './protocol.js';

type Choices = Record<ApprovalChoice, [string, string]>;
const tool: Choices = {
  once: ['本次允许', '仅执行这一次'],
  turn: ['本轮允许', '本轮同一能力不再询问'],
  allow: ['限时允许', '同一工具和具体路径或命令，默认 30 分钟'],
  deny: ['拒绝', '阻止本次操作'],
  cancel: ['取消任务', '停止当前任务'],
};
const approve: [string, string] = ['批准计划', '仅确认这份计划'];
export const approvalCopy = {
  tool,
  plan: { once: approve, turn: approve, allow: approve, deny: ['退回修改', '要求重新提交计划'], cancel: tool.cancel } satisfies Choices,
};
