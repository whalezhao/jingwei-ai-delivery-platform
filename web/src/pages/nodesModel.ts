/** AI 云服务器页的纯逻辑：概览统计与 Claude 进程分类（无 React / i18n 依赖）。 */

export interface CloudServerLike {
  status: string;
  running_tasks: number;
  running_by_type?: Record<string, number> | null;
}

export type ProcessCategory = "plan" | "dev" | "review" | "other";

const CATEGORY_OF_TYPE: Record<string, ProcessCategory> = {
  plan_turn: "plan",
  dev_task: "dev",
  mr_review: "review",
  egm_review: "review",
};

const CATEGORY_ORDER: ProcessCategory[] = ["plan", "dev", "review", "other"];

/** 把后端的 running_by_type 归并成 方案/开发/评审/其他 四类，只保留数量 > 0 的类别。 */
export function groupProcesses(
  byType?: Record<string, number> | null,
): { category: ProcessCategory; n: number }[] {
  const totals: Record<ProcessCategory, number> = { plan: 0, dev: 0, review: 0, other: 0 };
  for (const [type, n] of Object.entries(byType || {})) {
    if (!n) continue;
    totals[CATEGORY_OF_TYPE[type] ?? "other"] += n;
  }
  return CATEGORY_ORDER.filter((c) => totals[c] > 0).map((c) => ({ category: c, n: totals[c] }));
}

export interface CloudServerSummary {
  online: number;
  total: number;
  runningProcesses: number;
  idle: number;
}

/** 概览：在线台数、在线服务器的运行中 Claude 进程总数、在线且空闲（running=0）的台数。 */
export function summarizeServers(rows: CloudServerLike[]): CloudServerSummary {
  const online = rows.filter((r) => r.status === "online");
  return {
    online: online.length,
    total: rows.length,
    runningProcesses: online.reduce((sum, r) => sum + (r.running_tasks || 0), 0),
    idle: online.filter((r) => !r.running_tasks).length,
  };
}
