import { useId, useMemo, useState, type PointerEvent as ReactPointerEvent } from "react";
import { useTranslation } from "react-i18next";
import { Link2, Trash2, Zap } from "lucide-react";
import type { QaFlowEdge } from "../qa";
import { Button } from "../components/motion/button/index";
import { confirm } from "../ui/confirm";
import { flowPositions, NODE_H, NODE_W, type QaFlowNodeView } from "../lib/qaFlow";
import { cn } from "@/lib/utils";

interface DragState {
  caseId: string;
  startX: number;
  startY: number;
  originX: number;
  originY: number;
}

/**
 * 用例依赖画布：节点拖动、点「连线」再点目标建依赖、点连线删除。
 * 纯 SVG + 绝对定位，不引图编辑库；数据始终由父组件持有。
 */
export default function QaFlowGraph({
  nodes,
  edges,
  onChange,
  disabled = false,
}: {
  nodes: QaFlowNodeView[];
  edges: QaFlowEdge[];
  onChange: (nodes: QaFlowNodeView[], edges: QaFlowEdge[]) => void;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const [drag, setDrag] = useState<DragState | null>(null);
  const [connectFrom, setConnectFrom] = useState<string | null>(null);
  const markerId = `qa-flow-arrow-${useId().replace(/:/g, "")}`;

  const positions = useMemo(() => flowPositions(nodes, edges), [nodes, edges]);
  const displayNodes = useMemo(
    () =>
      nodes.map((node) => ({
        ...node,
        x: node.x ?? positions.get(node.case_id)?.x ?? 40,
        y: node.y ?? positions.get(node.case_id)?.y ?? 40,
      })),
    [nodes, positions],
  );
  const byId = useMemo(
    () => new Map(displayNodes.map((node) => [node.case_id, node])),
    [displayNodes],
  );

  const width = Math.max(760, ...displayNodes.map((node) => (node.x ?? 0) + NODE_W + 80));
  const height = Math.max(360, ...displayNodes.map((node) => (node.y ?? 0) + NODE_H + 80));

  const moveNode = (caseId: string, x: number, y: number) => {
    onChange(
      nodes.map((node) => (node.case_id === caseId ? { ...node, x, y } : node)),
      edges,
    );
  };

  const autoLayout = () => {
    const layout = flowPositions(nodes, edges);
    onChange(
      nodes.map((node) => ({
        ...node,
        x: layout.get(node.case_id)?.x ?? node.x ?? 40,
        y: layout.get(node.case_id)?.y ?? node.y ?? 40,
      })),
      edges,
    );
  };

  const connect = (targetId: string) => {
    if (!connectFrom || connectFrom === targetId) {
      setConnectFrom(null);
      return;
    }
    const exists = edges.some(
      (edge) => edge.case_id === targetId && edge.depends_on_case_id === connectFrom,
    );
    if (!exists) {
      onChange(nodes, [...edges, { case_id: targetId, depends_on_case_id: connectFrom }]);
    }
    setConnectFrom(null);
  };

  const requestRemoveEdge = async (edge: QaFlowEdge) => {
    if (disabled) return;
    const from = byId.get(edge.depends_on_case_id)?.name ?? edge.depends_on_case_id;
    const to = byId.get(edge.case_id)?.name ?? edge.case_id;
    const ok = await confirm({
      title: t("qa.flows.deleteEdgeTitle"),
      description: t("qa.flows.deleteEdgeDesc", { from, to }),
      confirmText: t("common.delete"),
      danger: true,
    });
    if (!ok) return;
    onChange(
      nodes,
      edges.filter(
        (item) =>
          !(
            item.case_id === edge.case_id &&
            item.depends_on_case_id === edge.depends_on_case_id
          ),
      ),
    );
  };

  const removeNode = (caseId: string) => {
    onChange(
      nodes.filter((node) => node.case_id !== caseId),
      edges.filter(
        (edge) => edge.case_id !== caseId && edge.depends_on_case_id !== caseId,
      ),
    );
  };

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="outline" disabled={disabled} onClick={autoLayout}>
          <Zap className="size-3.5" />
          {t("qa.flows.autoLayout")}
        </Button>
        <span className="text-[0.75rem] text-muted-foreground">
          {connectFrom
            ? t("qa.flows.connectHintActive")
            : t("qa.flows.connectHint")}
        </span>
      </div>
      {/* eslint-disable-next-line jsx-a11y/click-events-have-key-events, jsx-a11y/no-static-element-interactions -- 画布空白点击仅取消连线，节点与连线自身可键盘操作 */}
      <div
        className="relative min-h-[360px] w-full overflow-auto rounded-lg border border-border bg-card"
        style={{
          backgroundImage: "radial-gradient(circle, var(--border) 1px, transparent 1px)",
          backgroundSize: "16px 16px",
        }}
        onClick={() => setConnectFrom(null)}
      >
        <div className="relative" style={{ width, height }}>
          <svg
            width={width}
            height={height}
            className="pointer-events-none absolute inset-0"
          >
            <defs>
              <marker
                id={markerId}
                markerWidth="8"
                markerHeight="8"
                refX="7"
                refY="4"
                orient="auto"
              >
                <path d="M0,0 L8,4 L0,8 Z" fill="currentColor" className="text-muted-foreground" />
              </marker>
            </defs>
            {edges.map((edge) => {
              const source = byId.get(edge.depends_on_case_id);
              const target = byId.get(edge.case_id);
              if (!source || !target) return null;
              const x1 = (source.x ?? 0) + NODE_W;
              const y1 = (source.y ?? 0) + NODE_H / 2;
              const x2 = target.x ?? 0;
              const y2 = (target.y ?? 0) + NODE_H / 2;
              const path = `M ${x1} ${y1} C ${x1 + 70} ${y1}, ${x2 - 70} ${y2}, ${x2} ${y2}`;
              return (
                <g
                  key={`${edge.case_id}-${edge.depends_on_case_id}`}
                  role="button"
                  tabIndex={disabled ? undefined : 0}
                  aria-label={t("qa.flows.edgeAria", {
                    from: source.name,
                    to: target.name,
                  })}
                  data-testid="qa-flow-edge"
                  className="qa-flow-edge pointer-events-auto outline-none"
                  onKeyDown={(event) => {
                    if (
                      event.key === "Delete" ||
                      event.key === "Backspace" ||
                      event.key === "Enter" ||
                      event.key === " "
                    ) {
                      event.preventDefault();
                      event.stopPropagation();
                      void requestRemoveEdge(edge);
                    }
                  }}
                >
                  <path
                    d={path}
                    stroke="transparent"
                    strokeWidth={24}
                    fill="none"
                    className={disabled ? "" : "cursor-pointer"}
                    onClick={(event) => {
                      event.stopPropagation();
                      void requestRemoveEdge(edge);
                    }}
                  >
                    <title>{t("qa.flows.clickEdgeToDelete")}</title>
                  </path>
                  <path
                    d={path}
                    stroke="currentColor"
                    className="qa-flow-edge-visible text-muted-foreground"
                    strokeWidth={1.5}
                    fill="none"
                    markerEnd={`url(#${markerId})`}
                    style={{ pointerEvents: "none" }}
                  />
                </g>
              );
            })}
          </svg>

          {displayNodes.map((node) => {
            const selected = connectFrom === node.case_id;
            return (
              <div
                key={node.case_id}
                role={disabled ? undefined : "button"}
                tabIndex={disabled ? undefined : 0}
                aria-label={t("qa.flows.nodeAria", { name: node.name })}
                aria-pressed={connectFrom ? selected : undefined}
                className={cn(
                  "absolute rounded-lg border bg-card px-2.5 py-2 shadow-sm outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-inset",
                  selected ? "border-primary ring-1 ring-primary" : "border-border",
                  disabled ? "" : "cursor-grab active:cursor-grabbing",
                )}
                style={{ left: node.x ?? 0, top: node.y ?? 0, width: NODE_W, minHeight: NODE_H }}
                onClick={(event) => {
                  event.stopPropagation();
                  if (connectFrom) connect(node.case_id);
                }}
                onKeyDown={(event) => {
                  if (disabled) return;
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    event.stopPropagation();
                    if (connectFrom && connectFrom !== node.case_id) connect(node.case_id);
                    else setConnectFrom(node.case_id);
                    return;
                  }
                  const step = event.shiftKey ? 40 : 10;
                  const delta =
                    event.key === "ArrowLeft"
                      ? [-step, 0]
                      : event.key === "ArrowRight"
                        ? [step, 0]
                        : event.key === "ArrowUp"
                          ? [0, -step]
                          : event.key === "ArrowDown"
                            ? [0, step]
                            : null;
                  if (!delta) return;
                  event.preventDefault();
                  event.stopPropagation();
                  moveNode(
                    node.case_id,
                    Math.max(0, (node.x ?? 0) + delta[0]),
                    Math.max(0, (node.y ?? 0) + delta[1]),
                  );
                }}
              >
                <div
                  className="select-none touch-none"
                  onPointerDown={(event: ReactPointerEvent<HTMLDivElement>) => {
                    if (disabled) return;
                    event.stopPropagation();
                    event.currentTarget.setPointerCapture(event.pointerId);
                    setDrag({
                      caseId: node.case_id,
                      startX: event.clientX,
                      startY: event.clientY,
                      originX: node.x ?? 0,
                      originY: node.y ?? 0,
                    });
                  }}
                  onPointerMove={(event) => {
                    if (!drag || drag.caseId !== node.case_id) return;
                    moveNode(
                      node.case_id,
                      Math.max(0, drag.originX + event.clientX - drag.startX),
                      Math.max(0, drag.originY + event.clientY - drag.startY),
                    );
                  }}
                  onPointerUp={(event) => {
                    if (drag?.caseId === node.case_id) {
                      event.currentTarget.releasePointerCapture(event.pointerId);
                      setDrag(null);
                    }
                  }}
                >
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="truncate text-[0.8125rem] font-medium text-foreground">
                      {node.name}
                    </span>
                    {node.priority ? (
                      <span className="rounded bg-muted px-1 text-[0.625rem] text-muted-foreground">
                        {node.priority}
                      </span>
                    ) : null}
                    {node.condition ? (
                      <span className="rounded bg-violet/10 px-1 text-[0.625rem] text-violet">
                        {t("qa.flows.conditionBadge")}
                      </span>
                    ) : null}
                    {(node.repeat_count ?? 1) > 1 ? (
                      <span className="rounded bg-primary/10 px-1 text-[0.625rem] text-primary">
                        ×{node.repeat_count}
                      </span>
                    ) : null}
                  </div>
                  <div className="mt-0.5 truncate text-[0.6875rem] text-muted-foreground">
                    {node.feature_name || "—"}
                  </div>
                </div>
                <div className="mt-1.5 flex items-center gap-1">
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={disabled}
                    onClick={(event) => {
                      event.stopPropagation();
                      setConnectFrom(node.case_id);
                    }}
                  >
                    <Link2 className="size-3.5" />
                    {t("qa.flows.connect")}
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    className="text-destructive"
                    disabled={disabled}
                    onClick={(event) => {
                      event.stopPropagation();
                      removeNode(node.case_id);
                    }}
                  >
                    <Trash2 className="size-3.5" />
                  </Button>
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
