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

/** Keep the backend message verbatim. Only structured failure fields drive advice. */
export function recoveryHint(kind?: string, retryable?: boolean): string {
  let hint: string;
  switch (kind) {
    case 'network': hint = '网络连接异常 · 检查网络、代理和服务地址。'; break;
    case 'llm': hint = '模型请求失败 · 用 /model 检查模型，或用 /setup 核对配置。'; break;
    case 'permission': hint = '权限不足 · 核对目标访问权限，使用 /permissions 查看会话授权。'; break;
    case 'integrity': hint = '记录完整性异常 · 保留原始账本，查看证据链中的异常位置。'; break;
    case 'tool': hint = '工具执行失败 · 核对命令、路径和依赖。'; break;
    case 'internal': hint = '执行异常 · 保留错误信息和复现步骤。'; break;
    default: hint = '';
  }
  return [hint, retryable === true ? '确认已有操作的结果后可重试。' : ''].filter(Boolean).join(' ');
}
