import type { QaReportData } from "../../qa";

export type ReportSource = {
  report: QaReportData;
  assetUrl: (relative: string) => string;
};

type Structured = {
  available: boolean;
  data: QaReportData | null;
  fallback_run_id?: string | null;
};

/**
 * 批次报告的结构化数据源：优先后端聚合的 batch-report；老批次只落了一个 run
 * 的报告时后端给 fallback_run_id，退回该 run 的 report-structured 与资源路径。
 */
export async function loadBatchReport(
  bid: string,
  get: <T>(path: string) => Promise<T>,
  base = "",
): Promise<ReportSource | null> {
  const structured = await get<Structured>(`/api/batches/${bid}/report-structured`).catch(
    () => null,
  );
  if (structured?.available && structured.data) {
    return {
      report: structured.data,
      assetUrl: (relative) => `${base}/api/batches/${bid}/report-assets/${relative}`,
    };
  }
  const fid = structured?.fallback_run_id;
  if (!fid) return null;
  const run = await get<Structured>(`/api/runs/${fid}/report-structured`).catch(() => null);
  if (!run?.available || !run.data) return null;
  return {
    report: run.data,
    assetUrl: (relative) => `${base}/reports/${fid}/markdown/${relative}`,
  };
}
