/** AI 用例草稿页的步骤 / YAML 对照视图：按 YAML 节点成对成行，同一行左右等高，共用一个滚动容器。 */
import { useId, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Bug, Check, Copy, FileCode2, ListChecks, Minus, Plus, SquarePen } from "lucide-react";
import { toast } from "../../ui/toast";
import SearchSelect from "../../ui/SearchSelect";
import {
  NODE_LABELS,
  STEP_TONES,
  parseStepOptions,
  stepsAligned,
  type Step,
  type StepOption,
  type YamlRow,
} from "./stepYaml";

const optFieldCls =
  "mt-1 h-8 min-w-0 w-full rounded-md border border-border bg-background px-2 py-1 text-[0.75rem] text-foreground outline-none focus:border-primary/60";

/** 气泡里的可调项：按节点类型展示后端 _merge_step_options 支持的字段 */
function StepOptionsForm({
  kind,
  opt,
  onChange,
  disabled = false,
}: {
  kind: string;
  opt: StepOption;
  onChange: (patch: StepOption) => void;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const uid = useId();
  const cacheId = `${uid}-cache`;
  const deepId = `${uid}-deep`;
  const effortId = `${uid}-effort`;
  const canAct = kind === "aiAct";
  const canWait = kind === "aiWaitFor";
  const canAssert = kind === "aiAssert";
  if (!canAct && !canWait && !canAssert) {
    return (
      <div className="mt-2 border-t border-border/70 pt-1.5 text-[0.6875rem] text-muted-foreground">
        {t("qa.case.stepNoOpts")}
      </div>
    );
  }
  return (
    <div className="mt-2 grid gap-2 border-t border-border/70 pt-2 sm:grid-cols-2">
      {canAct && (
        <>
          <div className="block text-[0.6875rem] text-muted-foreground">
            <label className="block" htmlFor={cacheId} title={t("qa.case.aiCacheTip")}>
              {t("qa.case.stepCacheable")}
            </label>
            <SearchSelect
              id={cacheId}
              disabled={disabled}
              value={opt.cache === true ? "true" : opt.cache === false ? "false" : ""}
              onChange={(v) =>
                onChange({ cache: v === "" || v == null ? null : String(v) === "true" })
              }
              options={[
                { value: "", label: t("qa.case.stepDefault") },
                { value: "true", label: t("qa.case.stepCacheOn") },
                { value: "false", label: t("qa.case.stepCacheOff") },
              ]}
              placeholder={t("qa.case.stepCacheable")}
              searchPlaceholder={t("common.search")}
              className={optFieldCls}
            />
          </div>
          <div className="block text-[0.6875rem] text-muted-foreground">
            <label className="block" htmlFor={deepId} title={t("qa.case.aiDeepLocateTip")}>
              {t("qa.case.stepDeepLocate")}
            </label>
            <SearchSelect
              id={deepId}
              disabled={disabled}
              value={opt.deep === true ? "true" : opt.deep === false ? "false" : ""}
              onChange={(v) =>
                onChange({ deep: v === "" || v == null ? null : String(v) === "true" })
              }
              options={[
                { value: "", label: t("qa.case.stepDefault") },
                { value: "true", label: t("qa.case.stepDeepOn") },
                { value: "false", label: t("qa.case.stepDeepOff") },
              ]}
              placeholder={t("qa.case.stepDeepLocate")}
              searchPlaceholder={t("common.search")}
              className={optFieldCls}
            />
          </div>
          <div className="block text-[0.6875rem] text-muted-foreground">
            <label className="block" htmlFor={effortId}>
              {t("qa.case.stepEffort")}
            </label>
            <SearchSelect
              id={effortId}
              disabled={disabled}
              value={opt.effort === "fast" || opt.effort === "deepThink" ? opt.effort : ""}
              onChange={(v) =>
                onChange({
                  effort: (v == "" || v == null ? "balance" : String(v)) as StepOption["effort"],
                })
              }
              options={[
                { value: "", label: t("qa.case.stepEffortDefault") },
                { value: "fast", label: t("qa.case.stepEffortFast") },
                { value: "deepThink", label: t("qa.case.stepEffortDeep") },
              ]}
              placeholder={t("qa.case.stepEffort")}
              searchPlaceholder={t("common.search")}
              className={optFieldCls}
            />
          </div>
        </>
      )}
      {canWait && (
        <label className="block text-[0.6875rem] text-muted-foreground">
          {t("qa.case.stepTimeoutMs")}
          <input
            disabled={disabled}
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
        <label className="block text-[0.6875rem] text-muted-foreground sm:col-span-2">
          {t("qa.case.stepMessage")}
          <input
            disabled={disabled}
            value={opt.message ?? ""}
            onChange={(e) => onChange({ message: e.target.value })}
            placeholder={t("qa.case.stepMessagePlaceholder")}
            className={optFieldCls}
          />
        </label>
      )}
      <label
        className={`block text-[0.6875rem] text-muted-foreground ${
          canAct || canAssert ? "sm:col-span-2" : ""
        }`}
      >
        {t("qa.case.stepContext")}
        <textarea
          disabled={disabled}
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

function StepBubble({
  step,
  tone,
  blockLines,
  onStepOptionChange,
  onDebugStep,
  debugDisabled,
  optionsDisabled = false,
}: {
  step: Step;
  tone: number;
  blockLines: string[];
  onStepOptionChange: (step: Step, patch: StepOption) => void;
  onDebugStep: (step: Step) => void;
  debugDisabled?: boolean;
  optionsDisabled?: boolean;
}) {
  const { t } = useTranslation();
  const palette = STEP_TONES[tone % STEP_TONES.length];
  const nodeLabel = NODE_LABELS[step.kind];
  const label = nodeLabel ? t(nodeLabel[0]) : step.kind;
  const opt = parseStepOptions(step.kind, blockLines);
  return (
    <article
      data-testid="qa-step-bubble"
      data-step={`${step.case_index}:${step.index}`}
      className="min-w-0 rounded-2xl rounded-tl-sm border border-border bg-card px-3 py-2.5 shadow-sm"
      style={{ borderLeft: `3px solid ${palette.line}` }}
    >
      <div className="flex flex-wrap items-center gap-1.5 text-[0.6875rem]">
        <span className="font-semibold text-foreground">
          {t("qa.case.aiStepNo", { n: step.index + 1 })}
        </span>
        <span
          className="rounded-full px-1.5 py-0.5 font-mono text-[0.625rem] text-foreground/80"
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
          className="ml-auto inline-flex shrink-0 items-center gap-1 rounded-full border border-border bg-background px-2 py-0.5 text-[0.6875rem] font-medium text-primary transition-colors hover:border-primary/40 hover:bg-primary/10 disabled:cursor-not-allowed disabled:opacity-50"
        >
          <Bug className="size-3" />
          {t("qa.case.debugStep")}
        </button>
      </div>
      <div className="mt-1.5 whitespace-pre-wrap break-words text-[0.8125rem] leading-relaxed text-foreground">
        {step.text}
      </div>
      <StepOptionsForm
        kind={step.kind}
        opt={opt}
        disabled={optionsDisabled}
        onChange={(patch) => onStepOptionChange(step, patch)}
      />
    </article>
  );
}

function YamlBlock({
  lines,
  tone,
  step,
  fontSize,
}: {
  lines: { no: number; text: string }[];
  tone?: number;
  step?: Step;
  fontSize: number;
}) {
  const { t } = useTranslation();
  const palette = tone != null ? STEP_TONES[tone % STEP_TONES.length] : null;
  return (
    <div
      data-testid="qa-yaml-block"
      data-step={step ? `${step.case_index}:${step.index}` : undefined}
      className="flex min-w-0 flex-col overflow-hidden rounded-lg border border-border/70"
      style={
        palette
          ? {
              borderLeft: `3px solid ${palette.line}`,
              background: `${palette.line}12`,
            }
          : undefined
      }
    >
      {step && palette && (
        <div className="flex flex-wrap items-center gap-1.5 border-b border-border/50 px-2.5 py-1 text-[0.625rem]">
          <span className="font-semibold text-foreground">
            {t("qa.case.aiStepNo", { n: step.index + 1 })}
          </span>
          <span
            className="rounded-full px-1.5 py-0.5 font-mono text-[0.625rem] text-foreground/80"
            style={{ background: `${palette.line}26` }}
          >
            {step.kind}
          </span>
        </div>
      )}
      <pre
        className="thin-scroll m-0 min-w-0 overflow-x-auto px-2.5 py-1.5 font-mono leading-relaxed text-foreground"
        style={{ fontSize }}
      >
        {lines.map((l) => (
          <div key={l.no} data-line={l.no} className="flex">
            <span className="mr-3 w-6 shrink-0 select-none text-right text-muted-foreground/60">
              {l.no}
            </span>
            <span className="whitespace-pre">{l.text || " "}</span>
          </div>
        ))}
      </pre>
    </div>
  );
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

  /* 每个步骤在 steps 里的下标就是它在 YAML 着色里的 tone 号 */
  const toneByStep = useMemo(() => {
    const map = new Map<string, number>();
    steps.forEach((step, i) => map.set(`${step.case_index}:${step.index}`, i));
    return map;
  }, [steps]);

  const aligned = useMemo(() => stepsAligned(yaml, steps), [yaml, steps]);

  const paired = useMemo(
    () =>
      rows.map((row) => {
        const key = row.step
          ? `step:${row.step.case_index}:${row.step.index}`
          : `lines:${row.lines[0]?.no ?? "?"}-${row.lines.length}`;
        const tone = row.step
          ? (row.tone ?? toneByStep.get(`${row.step.case_index}:${row.step.index}`) ?? 0)
          : undefined;
        return { key, row, tone };
      }),
    [rows, toneByStep],
  );

  /* yamlRows 在步骤数对不上时会退回整块展示；没配上的步骤单独成行，气泡不丢 */
  const unmatchedSteps = useMemo(() => {
    const seen = new Set(
      rows.filter((row) => row.step).map((row) => `${row.step!.case_index}:${row.step!.index}`),
    );
    return steps
      .map((step, tone) => ({ step, tone }))
      .filter(({ step }) => !seen.has(`${step.case_index}:${step.index}`));
  }, [rows, steps]);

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
    <div className="flex flex-col gap-2" data-testid="qa-step-yaml-panel">
      <div className="grid gap-2 md:grid-cols-2 md:gap-3">
        <section
          className="flex min-w-0 items-center gap-1.5 rounded-lg border border-border bg-background/40 px-3 py-1.5 text-[0.6875rem] text-muted-foreground"
          data-testid="qa-steps-col"
          aria-label={t("qa.case.stepsColTitle")}
        >
          <ListChecks className="size-3.5 shrink-0" />
          <span>{t("qa.case.stepsColTitle")}</span>
          <span className="rounded bg-muted/70 px-1.5 py-0.5 font-mono text-[0.625rem]">
            {steps.length}
          </span>
        </section>
        <section
          className="flex min-w-0 flex-wrap items-center gap-1.5 rounded-lg border border-border bg-background/40 px-3 py-1.5 text-[0.6875rem] text-muted-foreground"
          data-testid="qa-yaml-col"
          aria-label={t("qa.case.yamlColTitle")}
        >
          <FileCode2 className="size-3.5 shrink-0" />
          <span className="shrink-0 whitespace-nowrap">{t("qa.case.yamlColTitle")}</span>
          <div className="ml-auto flex flex-wrap items-center justify-end gap-1">
            <button
              type="button"
              onClick={() => setFontSize((n) => Math.max(10, n - 1))}
              title={t("qa.case.yamlFontSmaller")}
              aria-label={t("qa.case.yamlFontSmaller")}
              className="relative grid size-5 place-items-center rounded text-muted-foreground after:absolute after:-inset-2.5 after:content-[''] hover:bg-muted hover:text-foreground whitespace-nowrap shrink-0"
            >
              <Minus className="size-3" />
            </button>
            <span className="w-7 text-center font-mono text-[0.625rem]">{fontSize}px</span>
            <button
              type="button"
              onClick={() => setFontSize((n) => Math.min(18, n + 1))}
              title={t("qa.case.yamlFontLarger")}
              aria-label={t("qa.case.yamlFontLarger")}
              className="relative grid size-5 place-items-center rounded text-muted-foreground after:absolute after:-inset-2.5 after:content-[''] hover:bg-muted hover:text-foreground whitespace-nowrap shrink-0"
            >
              <Plus className="size-3" />
            </button>
            <button
              type="button"
              onClick={() => void copyYaml()}
              title={t("qa.case.yamlCopy")}
              className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 hover:bg-muted hover:text-foreground whitespace-nowrap shrink-0"
            >
              {copied ? <Check className="size-3 text-success" /> : <Copy className="size-3" />}
              {t("qa.case.yamlCopy")}
            </button>
            <button
              type="button"
              onClick={() => setEditing((v) => !v)}
              title={editing ? t("qa.case.yamlDone") : t("qa.case.yamlEdit")}
              className={`inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded px-1.5 py-0.5 hover:bg-muted hover:text-foreground ${
                editing ? "bg-primary/10 text-primary" : ""
              }`}
            >
              <SquarePen className="size-3" />
              {editing ? t("qa.case.yamlDone") : t("qa.case.yamlEdit")}
            </button>
          </div>
        </section>
      </div>

      {!aligned ? (
        <div
          role="alert"
          data-testid="qa-step-mismatch"
          className="rounded-lg border border-warning/30 bg-warning/10 px-3 py-2 text-[0.75rem] text-warning"
        >
          {t("qa.case.stepMismatch")}
        </div>
      ) : null}

      {editing ? (
        <textarea
          aria-label="case.yaml"
          data-testid="qa-yaml-editor"
          value={yaml}
          onChange={(e) => onYamlChange(e.target.value)}
          spellCheck={false}
          className="thin-scroll block h-[min(60vh,560px)] w-full resize-y rounded-lg border border-border bg-background px-3 py-2.5 font-mono leading-relaxed text-foreground outline-none"
          style={{ fontSize }}
        />
      ) : (
        /* 单滚动容器：左右行天然同步，不再按比例对齐两列 */
        <div
          data-testid="qa-steps-scroll"
          className="thin-scroll max-h-[min(72vh,720px)] overflow-y-auto rounded-lg border border-border bg-background/40 p-3"
        >
          <div data-testid="qa-yaml-scroll" className="space-y-3">
            {paired.map(({ key, row, tone }) => (
              <div
                key={key}
                className="grid items-stretch gap-2 md:grid-cols-2 md:gap-3"
              >
                {row.step ? (
                  <StepBubble
                    step={row.step}
                    tone={tone ?? 0}
                    blockLines={row.lines.map((l) => l.text)}
                    onStepOptionChange={onStepOptionChange}
                    onDebugStep={onDebugStep}
                    debugDisabled={debugDisabled}
                    optionsDisabled={!aligned}
                  />
                ) : (
                  <div className="flex min-w-0 flex-col justify-center gap-0.5 rounded-lg border border-dashed border-border/70 px-3 py-2 text-[0.6875rem] text-muted-foreground">
                    {row.caseName ? (
                      <span className="truncate font-medium text-foreground/80">
                        {t("qa.case.aiCaseTitle", {
                          n: (row.caseIndex ?? 0) + 1,
                          name: row.caseName,
                        })}
                      </span>
                    ) : (
                      <span className="font-mono text-[0.625rem]">
                        {t("qa.case.yamlColTitle")} · L{row.lines[0]?.no ?? "?"}
                        {row.lines.length > 1
                          ? `–${row.lines[row.lines.length - 1]?.no ?? "?"}`
                          : ""}
                      </span>
                    )}
                  </div>
                )}
                <YamlBlock
                  lines={row.lines}
                  tone={tone}
                  step={row.step}
                  fontSize={fontSize}
                />
              </div>
            ))}
            {unmatchedSteps.map(({ step, tone }) => (
              <div
                key={`unmatched:${step.case_index}:${step.index}`}
                className="grid items-stretch gap-2 md:grid-cols-2 md:gap-3"
              >
                <StepBubble
                  step={step}
                  tone={tone}
                  blockLines={[]}
                  onStepOptionChange={onStepOptionChange}
                  onDebugStep={onDebugStep}
                  debugDisabled={debugDisabled}
                  optionsDisabled={!aligned}
                />
                <div className="flex min-h-[60px] min-w-0 items-center rounded-lg border border-dashed border-border/70 px-3 text-[0.6875rem] text-muted-foreground">
                  {t("qa.case.yamlStepUnmatched")}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
