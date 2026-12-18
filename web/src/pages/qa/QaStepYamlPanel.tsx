/** AI 用例草稿页的两列预览：左列步骤气泡、右列等宽 YAML，两列滚动位置按比例同步。 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Bug, Check, Copy, FileCode2, ListChecks, Minus, Plus, SquarePen } from "lucide-react";
import { toast } from "../../ui/toast";
import {
  NODE_LABELS,
  STEP_TONES,
  parseStepOptions,
  type Step,
  type StepOption,
  type YamlRow,
} from "./stepYaml";

const optFieldCls =
  "mt-1 w-full rounded-md border border-border bg-background px-2 py-1 text-[12px] text-foreground outline-none focus:border-primary/60";

/** 气泡里的可调项：按节点类型展示后端 _merge_step_options 支持的字段 */
function StepOptionsForm({
  kind,
  opt,
  onChange,
}: {
  kind: string;
  opt: StepOption;
  onChange: (patch: StepOption) => void;
}) {
  const { t } = useTranslation();
  const canAct = kind === "aiAct";
  const canWait = kind === "aiWaitFor";
  const canAssert = kind === "aiAssert";
  if (!canAct && !canWait && !canAssert) {
    return (
      <div className="mt-2 border-t border-border/70 pt-1.5 text-[11px] text-muted-foreground">
        {t("qa.case.stepNoOpts")}
      </div>
    );
  }
  return (
    <div className="mt-2 grid gap-2 border-t border-border/70 pt-2 sm:grid-cols-2">
      {canAct && (
        <>
          <label className="block text-[11px] text-muted-foreground">
            {t("qa.case.stepCacheable")}
            <select
              value={opt.cache === true ? "true" : opt.cache === false ? "false" : ""}
              onChange={(e) =>
                onChange({ cache: e.target.value === "" ? null : e.target.value === "true" })
              }
              title={t("qa.case.aiCacheTip")}
              className={optFieldCls}
            >
              <option value="">{t("qa.case.stepDefault")}</option>
              <option value="true">{t("qa.case.stepCacheOn")}</option>
              <option value="false">{t("qa.case.stepCacheOff")}</option>
            </select>
          </label>
          <label className="block text-[11px] text-muted-foreground">
            {t("qa.case.stepDeepLocate")}
            <select
              value={opt.deep === true ? "true" : opt.deep === false ? "false" : ""}
              onChange={(e) =>
                onChange({ deep: e.target.value === "" ? null : e.target.value === "true" })
              }
              title={t("qa.case.aiDeepLocateTip")}
              className={optFieldCls}
            >
              <option value="">{t("qa.case.stepDefault")}</option>
              <option value="true">{t("qa.case.stepDeepOn")}</option>
              <option value="false">{t("qa.case.stepDeepOff")}</option>
            </select>
          </label>
          <label className="block text-[11px] text-muted-foreground">
            {t("qa.case.stepEffort")}
            <select
              value={opt.effort === "fast" || opt.effort === "deepThink" ? opt.effort : ""}
              onChange={(e) =>
                onChange({
                  effort: (e.target.value || "balance") as StepOption["effort"],
                })
              }
              className={optFieldCls}
            >
              <option value="">{t("qa.case.stepEffortDefault")}</option>
              <option value="fast">{t("qa.case.stepEffortFast")}</option>
              <option value="deepThink">{t("qa.case.stepEffortDeep")}</option>
            </select>
          </label>
        </>
      )}
      {canWait && (
        <label className="block text-[11px] text-muted-foreground">
          {t("qa.case.stepTimeoutMs")}
          <input
            type="number"
            min={0}
            max={600000}
            step={1000}
            placeholder="15000"
            value={opt.timeoutMs ?? ""}
            onChange={(e) => {
              const raw = e.target.value.trim();
              if (!raw) {
                onChange({ timeoutMs: null });
                return;
              }
              const n = Number(raw);
              if (Number.isFinite(n)) {
                onChange({ timeoutMs: Math.max(0, Math.min(600000, Math.round(n))) });
              }
            }}
            title={t("qa.case.aiTimeoutTip")}
            className={optFieldCls}
          />
        </label>
      )}
      {canAssert && (
        <label className="block text-[11px] text-muted-foreground sm:col-span-2">
          {t("qa.case.stepMessage")}
          <input
            value={opt.message ?? ""}
            onChange={(e) => onChange({ message: e.target.value })}
            placeholder={t("qa.case.stepMessagePlaceholder")}
            className={optFieldCls}
          />
        </label>
      )}
      <label
        className={`block text-[11px] text-muted-foreground ${
          canAct || canAssert ? "sm:col-span-2" : ""
        }`}
      >
        {t("qa.case.stepContext")}
        <textarea
          rows={2}
          value={opt.context ?? ""}
          onChange={(e) => onChange({ context: e.target.value })}
          placeholder={t("qa.case.stepContextPlaceholder")}
          className={`${optFieldCls} resize-y`}
        />
      </label>
    </div>
  );
}

interface Props {
  yaml: string;
  steps: Step[];
  rows: YamlRow[];
  onYamlChange: (yaml: string) => void;
  onStepOptionChange: (step: Step, patch: StepOption) => void;
  onDebugStep: (step: Step) => void;
  debugDisabled?: boolean;
}

export default function QaStepYamlPanel({
  yaml,
  steps,
  rows,
  onYamlChange,
  onStepOptionChange,
  onDebugStep,
  debugDisabled,
}: Props) {
  const { t } = useTranslation();
  const [editing, setEditing] = useState(false);
  const [fontSize, setFontSize] = useState(12);
  const [copied, setCopied] = useState(false);
  const stepsRef = useRef<HTMLDivElement>(null);
  const yamlRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const scrollLock = useRef<"steps" | "yaml" | null>(null);
  const lockTimer = useRef<number | null>(null);

  /* 每个步骤在 steps 里的下标就是它在 YAML 着色里的 tone 号 */
  const groups = useMemo(() => {
    const result: { caseIndex: number; caseName: string; items: { step: Step; tone: number }[] }[] = [];
    const byCase = new Map<number, (typeof result)[number]>();
    steps.forEach((step, i) => {
      let group = byCase.get(step.case_index);
      if (!group) {
        group = { caseIndex: step.case_index, caseName: step.case || "", items: [] };
        byCase.set(step.case_index, group);
        result.push(group);
      }
      group.items.push({ step, tone: i });
    });
    return result;
  }, [steps]);

  const yamlPane = useCallback((): HTMLElement | null => {
    return editing ? textareaRef.current : yamlRef.current;
  }, [editing]);

  /** 任一列滚动时，把另一列按可滚动比例同步过去；锁住回写事件避免两边互相抖动。 */
  const syncScroll = useCallback(
    (from: "steps" | "yaml") => {
      const lock = scrollLock.current;
      if (lock && lock !== from) return;
      const source = from === "steps" ? stepsRef.current : yamlPane();
      const target = from === "steps" ? yamlPane() : stepsRef.current;
      if (!source || !target) return;
      const sourceMax = source.scrollHeight - source.clientHeight;
      const targetMax = target.scrollHeight - target.clientHeight;
      if (sourceMax <= 0 || targetMax <= 0) return;
      const ratio = Math.max(0, Math.min(1, source.scrollTop / sourceMax));
      scrollLock.current = from;
      target.scrollTop = ratio * targetMax;
      if (lockTimer.current != null) window.clearTimeout(lockTimer.current);
      lockTimer.current = window.setTimeout(() => {
        scrollLock.current = null;
        lockTimer.current = null;
      }, 80);
    },
    [yamlPane],
  );

  useEffect(
    () => () => {
      if (lockTimer.current != null) window.clearTimeout(lockTimer.current);
    },
    [],
  );

  const copyYaml = async () => {
    try {
      await navigator.clipboard.writeText(yaml);
      setCopied(true);
      toast.success(t("qa.case.yamlCopied"));
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      toast.error(t("qa.case.yamlCopyFailed"));
    }
  };

  return (
    <div
      className="grid gap-3 md:grid-cols-2"
      data-testid="qa-step-yaml-panel"
    >
      {/* 左列：步骤气泡 */}
      <section
        className="flex min-w-0 flex-col overflow-hidden rounded-lg border border-border bg-background/40"
        data-testid="qa-steps-col"
        aria-label={t("qa.case.stepsColTitle")}
      >
        <header className="flex items-center gap-1.5 border-b border-border px-3 py-1.5 text-[11px] text-muted-foreground">
          <ListChecks className="size-3.5" />
          <span>{t("qa.case.stepsColTitle")}</span>
          <span className="rounded bg-muted/70 px-1.5 py-0.5 font-mono text-[10.5px]">
            {steps.length}
          </span>
        </header>
        <div
          ref={stepsRef}
          data-testid="qa-steps-scroll"
          onScroll={() => syncScroll("steps")}
          className="thin-scroll h-[460px] space-y-3 overflow-y-auto p-3"
        >
          {groups.map((group) => (
            <div key={group.caseIndex} className="space-y-2.5">
              <div className="flex items-center gap-1.5 text-[11px] font-medium text-muted-foreground">
                <span className="truncate">
                  {t("qa.case.aiCaseTitle", {
                    n: group.caseIndex + 1,
                    name: group.caseName || "—",
                  })}
                </span>
              </div>
              {group.items.map(({ step, tone }) => {
                const palette = STEP_TONES[tone % STEP_TONES.length];
                const nodeLabel = NODE_LABELS[step.kind];
                const label = nodeLabel ? t(nodeLabel[0]) : step.kind;
                const opt = parseStepOptions(
                  step.kind,
                  (rows.find(
                    (row) =>
                      row.step &&
                      row.step.case_index === step.case_index &&
                      row.step.index === step.index,
                  )?.lines ?? []).map((l) => l.text),
                );
                return (
                  <article
                    key={`${step.case_index}:${step.index}`}
                    data-testid="qa-step-bubble"
                    data-step={`${step.case_index}:${step.index}`}
                    className="rounded-2xl rounded-tl-sm border border-border bg-card px-3 py-2.5 shadow-sm"
                    style={{
                      borderLeft: `3px solid ${palette.line}`,
                    }}
                  >
                    <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                      <span className="font-semibold text-foreground">
                        {t("qa.case.aiStepNo", { n: step.index + 1 })}
                      </span>
                      <span
                        className="rounded-full px-1.5 py-0.5 font-mono text-[10.5px] text-foreground/80"
                        style={{ background: `${palette.line}26` }}
                      >
                        {step.kind}
                      </span>
                      <span className="text-muted-foreground">{label}</span>
                      <button
                        type="button"
                        data-testid="qa-step-debug"
                        onClick={() => onDebugStep(step)}
                        disabled={debugDisabled}
                        title={t("qa.case.debugStepTitle")}
                        className="ml-auto inline-flex shrink-0 items-center gap-1 rounded-full border border-border bg-background px-2 py-0.5 text-[11px] font-medium text-primary transition-colors hover:border-primary/40 hover:bg-primary/10 disabled:cursor-not-allowed disabled:opacity-50"
                      >
                        <Bug className="size-3" />
                        {t("qa.case.debugStep")}
                      </button>
                    </div>
                    <div className="mt-1.5 whitespace-pre-wrap break-words text-[13px] leading-relaxed text-foreground">
                      {step.text}
                    </div>
                    <StepOptionsForm
                      kind={step.kind}
                      opt={opt}
                      onChange={(patch) => onStepOptionChange(step, patch)}
                    />
                  </article>
                );
              })}
            </div>
          ))}
        </div>
      </section>

      {/* 右列：等宽 YAML */}
      <section
        className="flex min-w-0 flex-col overflow-hidden rounded-lg border border-border bg-background/40"
        data-testid="qa-yaml-col"
        aria-label={t("qa.case.yamlColTitle")}
      >
        <header className="flex items-center gap-1.5 border-b border-border px-3 py-1.5 text-[11px] text-muted-foreground">
          <FileCode2 className="size-3.5" />
          <span>{t("qa.case.yamlColTitle")}</span>
          <span className="font-mono">case.yaml</span>
          <div className="ml-auto flex items-center gap-1">
            <button
              type="button"
              onClick={() => setFontSize((n) => Math.max(10, n - 1))}
              title={t("qa.case.yamlFontSmaller")}
              aria-label={t("qa.case.yamlFontSmaller")}
              className="grid size-5 place-items-center rounded text-muted-foreground hover:bg-muted hover:text-foreground"
            >
              <Minus className="size-3" />
            </button>
            <span className="w-7 text-center font-mono text-[10.5px]">{fontSize}px</span>
            <button
              type="button"
              onClick={() => setFontSize((n) => Math.min(18, n + 1))}
              title={t("qa.case.yamlFontLarger")}
              aria-label={t("qa.case.yamlFontLarger")}
              className="grid size-5 place-items-center rounded text-muted-foreground hover:bg-muted hover:text-foreground"
            >
              <Plus className="size-3" />
            </button>
            <button
              type="button"
              onClick={() => void copyYaml()}
              title={t("qa.case.yamlCopy")}
              className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 hover:bg-muted hover:text-foreground"
            >
              {copied ? <Check className="size-3 text-success" /> : <Copy className="size-3" />}
              {t("qa.case.yamlCopy")}
            </button>
            <button
              type="button"
              onClick={() => setEditing((v) => !v)}
              title={editing ? t("qa.case.yamlDone") : t("qa.case.yamlEdit")}
              className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 hover:bg-muted hover:text-foreground ${
                editing ? "bg-primary/10 text-primary" : ""
              }`}
            >
              <SquarePen className="size-3" />
              {editing ? t("qa.case.yamlDone") : t("qa.case.yamlEdit")}
            </button>
          </div>
        </header>
        {editing ? (
          <textarea
            ref={textareaRef}
            aria-label="case.yaml"
            data-testid="qa-yaml-editor"
            value={yaml}
            onChange={(e) => onYamlChange(e.target.value)}
            onScroll={() => syncScroll("yaml")}
            spellCheck={false}
            className="thin-scroll h-[460px] w-full resize-none border-0 bg-background px-3 py-2.5 font-mono leading-relaxed text-foreground outline-none"
            style={{ fontSize }}
          />
        ) : (
          <div
            ref={yamlRef}
            data-testid="qa-yaml-scroll"
            onScroll={() => syncScroll("yaml")}
            className="thin-scroll h-[460px] space-y-1.5 overflow-auto p-2"
          >
            {rows.map((row, i) => {
              const palette = row.tone != null ? STEP_TONES[row.tone % STEP_TONES.length] : null;
              return (
                <div
                  key={i}
                  data-testid="qa-yaml-block"
                  data-step={
                    row.step ? `${row.step.case_index}:${row.step.index}` : undefined
                  }
                  className="overflow-x-auto rounded-lg border border-border/70"
                  style={
                    palette
                      ? {
                          borderLeft: `3px solid ${palette.line}`,
                          background: `${palette.line}12`,
                        }
                      : undefined
                  }
                >
                  <pre
                    className="m-0 px-2.5 py-1.5 font-mono leading-relaxed text-foreground"
                    style={{ fontSize }}
                  >
                    {row.lines.map((l) => (
                      <div key={l.no} className="flex">
                        <span className="mr-3 w-6 shrink-0 select-none text-right text-muted-foreground/60">
                          {l.no}
                        </span>
                        <span className="whitespace-pre">{l.text || " "}</span>
                      </div>
                    ))}
                  </pre>
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
