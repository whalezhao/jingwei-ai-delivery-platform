import type { QaFlowCondition, QaFlowEdge } from "../qa";

/** 画布上用的节点视图：比后端返回的少几个只读字段，x/y 允许为空。 */
export interface QaFlowNodeView {
  case_id: string;
  name: string;
  feature_id?: string;
  feature_name?: string | null;
  priority?: string | null;
  x?: number | null;
  y?: number | null;
  condition?: QaFlowCondition | null;
  repeat_count?: number;
}

export const NODE_W = 200;
export const NODE_H = 78;
const GAP_X = 100;
const GAP_Y = 46;

/**
 * Kahn 分层：同一层的用例互不依赖。有环返回 null（编排必须是无环图）。
 * 只统计两端都在 nodes 里的边。
 */
export function dagLayers(ids: string[], edges: QaFlowEdge[]): string[][] | null {
  const nodes = new Set(ids);
  const indegree = new Map<string, number>(ids.map((id) => [id, 0]));
  const out = new Map<string, string[]>();
  for (const edge of edges) {
    if (!nodes.has(edge.case_id) || !nodes.has(edge.depends_on_case_id)) continue;
    indegree.set(edge.case_id, (indegree.get(edge.case_id) ?? 0) + 1);
    const list = out.get(edge.depends_on_case_id) ?? [];
    list.push(edge.case_id);
    out.set(edge.depends_on_case_id, list);
  }
  let layer = ids.filter((id) => (indegree.get(id) ?? 0) === 0);
  const layers: string[][] = [];
  let seen = 0;
  while (layer.length > 0) {
    layers.push(layer);
    const next: string[] = [];
    for (const id of layer) {
      seen += 1;
      for (const target of out.get(id) ?? []) {
        const left = (indegree.get(target) ?? 1) - 1;
        indegree.set(target, left);
        if (left === 0) next.push(target);
      }
    }
    layer = next;
  }
  return seen === ids.length ? layers : null;
}

/** 按 DAG 层给还没落过坐标的节点算一个默认位置。 */
export function flowPositions(
  nodes: QaFlowNodeView[],
  edges: QaFlowEdge[],
): Map<string, { x: number; y: number }> {
  const layers = dagLayers(
    nodes.map((node) => node.case_id),
    edges,
  ) ?? [nodes.map((node) => node.case_id)];
  const positions = new Map<string, { x: number; y: number }>();
  layers.forEach((layer, layerIndex) => {
    layer.forEach((caseId, rowIndex) => {
      positions.set(caseId, {
        x: 40 + layerIndex * (NODE_W + GAP_X),
        y: 40 + rowIndex * (NODE_H + GAP_Y),
      });
    });
  });
  return positions;
}
