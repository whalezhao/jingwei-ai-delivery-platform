import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import {
  ArrowLeft,
  Bot,
  CheckCircle2,
  ChevronLeft,
  ListChecks,
  Loader2,
  Save,
  Send,
  Sparkles,
  Square,
  Trash2,
  User,
  XCircle,
} from "lucide-react";
import Page from "../../ui/Page";
import SearchSelect from "../../ui/SearchSelect";
import { Button } from "../../components/motion/button/index";
import { confirm } from "../../ui/confirm";
import { toast } from "../../ui/toast";
import {
  listQaEnvironments,
  qa,
  qaStream,
  type QaCase,
  type QaEnv,
  type QaFeature,
  type QaSystem,
} from "../../qa";
import { Hint, QaNav } from "./kit";
import QaCaseTree from "./QaCaseTree";
import QaDebugModal, { type DebugTarget } from "./QaDebugModal";
import QaStepYamlPanel from "./QaStepYamlPanel";
import { updateStepOption, yamlErrorLine, yamlRows, type Step } from "./stepYaml";

interface ChatMessage {
  role: "user" | "assistant";
  content: string;
}

interface DraftState {
  messages: ChatMessage[];
  yaml: string | null;
  input: string;
}

interface ValidateResult {
  ok: boolean;
  errors: string[];
  case_count: number;
}

const PRIORITIES = ["P0", "P1", "P2", "P3"];

const fieldCls =
  "w-full rounded-lg border border-border-strong bg-background px-3 py-2 text-[0.8125rem] text-foreground outline-none transition-colors placeholder:text-muted-foreground/70 focus:border-primary focus:ring-2 focus:ring-primary focus:ring-inset";

const labelCls = "mb-1.5 block text-[0.75rem] font-medium text-muted-foreground";

function draftMetaKey(cid: string | undefined, fid: string | undefined) {
  let who = "anon";
  try {
    who = localStorage.getItem("vega_me") || "anon";
  } catch {
    /* localStorage 不可用时退化为匿名键 */
  }
  return `qa_case_draft_meta:${who}:${cid ? `case:${cid}` : `feature:${fid || ""}`}`;
}

/**
 * AI 用例草稿页：独立页面，同时承载「AI 生成用例」和「AI 修改用例」。
 * 路由：/qa/cases/new/:fid（新建）、/qa/cases/:cid/ai（修改已有用例）。
 * 左侧对话、右侧步骤/YAML 预览与用例元信息；对话草稿按人持久化到后端。
 */
export default function QaCaseDraft() {
  const { t } = useTranslation();
  const nav = useNavigate();
  const { fid, cid } = useParams();
  const isEdit = Boolean(cid);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [featureId, setFeatureId] = useState("");
  const [featureName, setFeatureName] = useState("");
  const [systemId, setSystemId] = useState<number | null>(null);
  const [modelReady, setModelReady] = useState<boolean | null>(null);
  const [featureOptions, setFeatureOptions] = useState<QaFeature[]>([]);

  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [yaml, setYaml] = useState<string | null>(null);
  const [yamlErrors, setYamlErrors] = useState<string[]>([]);
  const [steps, setSteps] = useState<Step[]>([]);
  const [diff, setDiff] = useState<string | null>(null);
  const [mode, setMode] = useState<"rewrite" | "append">("rewrite");
  const [busy, setBusy] = useState(false);
  const [hydrated, setHydrated] = useState(false);

  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [priority, setPriority] = useState("");
  const [defectIds, setDefectIds] = useState("");
  const [stageOverride, setStageOverride] = useState("");
  const [changeNote, setChangeNote] = useState("");
  const [saving, setSaving] = useState(false);

  const [validation, setValidation] = useState<ValidateResult | null>(null);
  const [saved, setSaved] = useState<{
    yaml: string | null;
    steps: Step[];
    name: string;
    description: string;
    priority: string;
    defectIds: string;
    stageOverride: string;
  } | null>(null);
  const [validating, setValidating] = useState(false);
  const [draftState, setDraftState] = useState<"idle" | "saving" | "saved">("idle");

  const [projectId, setProjectId] = useState<number | null>(null);
  const [environments, setEnvironments] = useState<QaEnv[]>([]);
  const [debugEnvId, setDebugEnvId] = useState<string | null>(null);
  const [debugTarget, setDebugTarget] = useState<DebugTarget | null>(null);
  const [debugOpen, setDebugOpen] = useState(false);

  const chatRef = useRef<HTMLDivElement>(null);
  const aliveRef = useRef(true);
  const streamRef = useRef<AbortController | null>(null);

  /* ------------------------------------------------------------ 初始化加载 */
  useEffect(() => {
    aliveRef.current = true;
    setLoading(true);
    setError("");
    setHydrated(false);
    setMessages([]);
    setInput("");
    setYaml(null);
    setYamlErrors([]);
    setSteps([]);
    setDiff(null);
    setValidation(null);
    setSaved(null);
    setMode("rewrite");
    setDraftState("idle");
    setFeatureOptions([]);
    setName("");
    setDescription("");
    setPriority("");
    setDefectIds("");
    setStageOverride("");
    setChangeNote("");
    setModelReady(null);
    setProjectId(null);
    setEnvironments([]);
    setDebugEnvId(null);
    setDebugTarget(null);
    setDebugOpen(false);

    (async () => {
      try {
        let f: QaFeature;
        let baseYaml: string | null = null;
        let baseSteps: Step[] = [];
        let draftPath: string;

        if (cid) {
          const c = await qa<QaCase>(`/api/cases/${cid}`);
          if (!aliveRef.current) return;
          f = await qa<QaFeature>(`/api/features/${c.feature_id}`);
          if (!aliveRef.current) return;
          baseYaml = c.yaml_content || null;
          baseSteps = c.steps || [];
          draftPath = `/api/cases/${cid}/ai-draft`;
          setSaved({
            yaml: baseYaml,
            steps: baseSteps,
            name: c.name,
            description: c.description || "",
            priority: c.priority || "",
            defectIds: c.defect_ids || "",
            stageOverride: c.stage_override || "",
          });
          setName(c.name);
          setDescription(c.description || "");
          setPriority(c.priority || "");
          setDefectIds(c.defect_ids || "");
          setStageOverride(c.stage_override || "");
        } else if (fid) {
          f = await qa<QaFeature>(`/api/features/${fid}`);
          if (!aliveRef.current) return;
          draftPath = `/api/features/${fid}/ai-draft`;
          setName(f.name);
        } else {
          setError(t("qa.caseEditor.notFound"));
          setLoading(false);
          return;
        }

        setFeatureId(f.id);
        setFeatureName(f.name);
        setYaml(baseYaml);
        setSteps(baseSteps);
        setSystemId(f.system_id);

        // 对话草稿：有就续上；YAML 优先用草稿里的（用户上次未保存的生成结果）
        try {
          const d = await qa<DraftState>(draftPath);
          if (!aliveRef.current) return;
          if (d.messages?.length) setMessages(d.messages);
          if (d.input) setInput(d.input);
          if (d.yaml != null && d.yaml !== "") setYaml(d.yaml);
        } catch {
          /* 草稿接口失败不阻塞页面，退化为本地空对话 */
        }

        // 模型配置、所属项目（调试台按项目选环境） + 新建时的功能切换列表
        let sysProjectId: number | null = null;
        try {
          const s = await qa<QaSystem>(`/api/systems/${f.system_id}`);
          if (aliveRef.current) setModelReady(Boolean(s.has_model_config));
          sysProjectId = s.project_id ?? null;
          if (aliveRef.current) setProjectId(sysProjectId);
        } catch {
          if (aliveRef.current) setModelReady(true);
        }
        if (sysProjectId != null) {
          try {
            const envs = await listQaEnvironments(sysProjectId);
            if (!aliveRef.current) return;
            setEnvironments(envs);
            let stored: string | null = null;
            try {
              stored = localStorage.getItem(`qa_debug_env:${sysProjectId}`);
            } catch {
              stored = null;
            }
            const preferred =
              envs.find((env) => env.id === stored) ??
              envs.find((env) => env.is_default) ??
              envs[0];
            setDebugEnvId(preferred?.id ?? null);
          } catch {
            /* 环境列表只是调试入口的可选项 */
          }
        }
        if (!cid) {
          try {
            const list = await qa<QaFeature[]>(`/api/systems/${f.system_id}/features`);
            if (aliveRef.current) setFeatureOptions(list);
          } catch {
            /* 功能列表只是切换入口 */
          }
        }
        // 草稿元数据（名称/优先级/描述）落在本地；后端草稿 schema 暂只存对话与 YAML
        try {
          const raw = localStorage.getItem(draftMetaKey(cid, fid));
          if (raw) {
            const meta = JSON.parse(raw);
            if (meta && typeof meta === "object") {
              if (typeof meta.name === "string") setName(meta.name);
              if (typeof meta.priority === "string") setPriority(meta.priority);
              if (typeof meta.description === "string") setDescription(meta.description);
            }
          }
        } catch {
          /* 草稿元数据损坏则忽略 */
        }
        if (aliveRef.current) setHydrated(true);
      } catch (e: any) {
        if (aliveRef.current) setError(e?.message || String(e));
      } finally {
        if (aliveRef.current) setLoading(false);
      }
    })();

    return () => {
      aliveRef.current = false;
    };
  }, [cid, fid, t]);

  /* ------------------------------------------------------------ 草稿自动保存 */
  useEffect(() => {
    if (!hydrated || !featureId) return;
    setDraftState("saving");
    const timer = window.setTimeout(async () => {
      const path = cid ? `/api/cases/${cid}/ai-draft` : `/api/features/${featureId}/ai-draft`;
      try {
        localStorage.setItem(
          draftMetaKey(cid, fid),
          JSON.stringify({ name, priority, description }),
        );
      } catch {
        /* localStorage 不可用时只依赖后端对话草稿 */
      }
      try {
        await qa(path, {
          method: "PUT",
          body: JSON.stringify({ messages, yaml, input }),
        });
        setDraftState("saved");
      } catch {
        setDraftState("idle");
      }
    }, 800);
    return () => window.clearTimeout(timer);
  }, [messages, yaml, input, name, priority, description, hydrated, featureId, cid, fid]);

  /* ------------------------------------------------------------ YAML 自动校验 */
  useEffect(() => {
    if (!hydrated) return;
    const text = yaml || "";
    if (!text.trim()) {
      setValidation(null);
      setValidating(false);
      setYamlErrors([]);
      return;
    }
    setValidating(true);
    const timer = window.setTimeout(async () => {
      try {
        const r = await qa<ValidateResult>("/api/cases/validate", {
          method: "POST",
          body: JSON.stringify({ yaml_content: text }),
        });
        if (!aliveRef.current) return;
        setValidation(r);
        setYamlErrors(r.errors || []);
      } catch (e: any) {
        if (!aliveRef.current) return;
        setValidation({ ok: false, errors: [e?.message || String(e)], case_count: 0 });
      } finally {
        if (aliveRef.current) setValidating(false);
      }
    }, 500);
    return () => window.clearTimeout(timer);
  }, [yaml, hydrated]);

  useEffect(() => {
    chatRef.current?.scrollTo({ top: chatRef.current.scrollHeight });
  }, [messages]);

  /* ------------------------------------------------------------ 对话发送 */
  const send = useCallback(
    async (overrideText?: string, overrideMode?: "rewrite" | "append") => {
      const text = (overrideText ?? input).trim();
      if (!text || busy || !featureId) return;
      if (modelReady === false) return;
      const sendMode = overrideMode || (mode === "append" && yaml ? "append" : "rewrite");
      const history = [...messages, { role: "user" as const, content: text }];
      setMessages([...history, { role: "assistant", content: "" }]);
      setInput("");
      setBusy(true);
      const ac = new AbortController();
      streamRef.current = ac;
      try {
        await qaStream(
          `/api/features/${featureId}/ai/case-draft/stream`,
          {
            messages: history,
            current_yaml: yaml || null,
            mode: sendMode,
          },
          (event, data) => {
            if (event === "delta") {
              setMessages((msgs) => {
                if (!msgs.length) return msgs;
                const next = [...msgs];
                const last = next[next.length - 1];
                next[next.length - 1] = { ...last, content: last.content + (data.text || "") };
                return next;
              });
            } else if (event === "done") {
              if (data.yaml != null) {
                setYaml(data.yaml);
                setYamlErrors(data.yaml_errors || []);
                setSteps(Array.isArray(data.steps) ? data.steps : []);
                setDiff(data.diff || null);
              }
              if (data.lock_violated) toast.error(t("qa.case.aiLocked"));
              setMessages((msgs) => {
                if (!msgs.length) return msgs;
                const next = [...msgs];
                next[next.length - 1] = {
                  role: "assistant",
                  content: data.reply || next[next.length - 1].content,
                };
                return next;
              });
            } else if (event === "error") {
              toast.error(data.message || t("qa.case.aiNoYaml"));
              setMessages((msgs) => {
                if (!msgs.length) return msgs;
                const next = [...msgs];
                next[next.length - 1] = { role: "assistant", content: data.message || "" };
                return next;
              });
            }
          },
          { signal: ac.signal },
        );
      } catch (e: any) {
        if (ac.signal.aborted) {
          toast.info(t("qa.case.aiStopped"));
          setMessages((msgs) => {
            if (!msgs.length) return msgs;
            const last = msgs[msgs.length - 1];
            return last.role === "assistant" && !last.content ? msgs.slice(0, -1) : msgs;
          });
        } else {
          toast.error(e?.message || String(e));
          setMessages((msgs) => msgs.slice(0, -1));
        }
      } finally {
        if (streamRef.current === ac) streamRef.current = null;
        setBusy(false);
      }
    },
    [input, busy, featureId, modelReady, mode, yaml, messages, t],
  );

  // 离开草稿页（含切换到其他功能/用例路由）时中止仍在进行的流式生成
  useEffect(() => {
    return () => {
      streamRef.current?.abort();
      streamRef.current = null;
    };
  }, [cid, fid]);

  const clearChat = async () => {
    const ok = await confirm({
      title: t("qa.case.aiClearChatConfirm"),
      confirmText: t("qa.common.delete"),
      danger: true,
    });
    if (!ok) return;
    setMessages([]);
    setDiff(null);
  };

  const draftDiffers = useMemo(() => {
    if (!isEdit || !saved) return false;
    return (
      yaml !== saved.yaml ||
      name !== saved.name ||
      description !== saved.description ||
      priority !== saved.priority ||
      defectIds !== saved.defectIds ||
      stageOverride !== saved.stageOverride
    );
  }, [isEdit, saved, yaml, name, description, priority, defectIds, stageOverride]);

  const discardDraft = async () => {
    if (!saved) return;
    const ok = await confirm({
      title: t("qa.case.discardDraftTitle"),
      description: t("qa.case.discardDraftDesc"),
      confirmText: t("qa.case.discardDraft"),
      danger: true,
    });
    if (!ok) return;
    setYaml(saved.yaml);
    setSteps(saved.steps);
    setName(saved.name);
    setDescription(saved.description);
    setPriority(saved.priority);
    setDefectIds(saved.defectIds);
    setStageOverride(saved.stageOverride);
    setMessages([]);
    setInput("");
    setDiff(null);
    setValidation(null);
    setYamlErrors([]);
  };

  /* ------------------------------------------------------------ 保存 */
  const save = async () => {
    if (saving || !featureId) return;
    if (!name.trim()) {
      toast.error(t("qa.caseEditor.needName"));
      return;
    }
    if (!yaml || !yaml.trim()) {
      toast.error(t("qa.caseEditor.needYaml"));
      return;
    }
    const currentErrors = validation?.ok === false ? validation.errors : yamlErrors;
    if (currentErrors.length > 0) {
      const ok = await confirm({
        title: t("qa.case.saveInvalidTitle"),
        description: t("qa.case.saveInvalidDesc", { n: currentErrors.length }),
        confirmText: t("qa.case.saveAnyway"),
        danger: true,
      });
      if (!ok) return;
    }
    const body = {
      name: name.trim(),
      description: description.trim() || null,
      priority: priority || null,
      defect_ids: defectIds.trim() || null,
      stage_override: stageOverride || null,
      yaml_content: yaml,
    };
    setSaving(true);
    try {
      if (isEdit && cid) {
        await qa(`/api/cases/${cid}`, {
          method: "PATCH",
          body: JSON.stringify({
            ...body,
            change_source: "ai_fix",
            change_note: changeNote.trim() || null,
          }),
        });
        toast.success(t("qa.common.saved"));
        try {
          localStorage.removeItem(draftMetaKey(cid, fid));
        } catch {
          /* ignore */
        }
        nav(`/qa/cases/${cid}/edit`, { replace: true });
      } else {
        const created = await qa<QaCase>(`/api/features/${featureId}/cases`, {
          method: "POST",
          body: JSON.stringify({ ...body, change_source: "ai" }),
        });
        toast.success(t("qa.caseEditor.created"));
        try {
          localStorage.removeItem(draftMetaKey(cid, fid));
        } catch {
          /* ignore */
        }
        nav(`/qa/cases/${created.id}/edit`, { replace: true });
      }
    } catch (e: any) {
      toast.error(e?.message || String(e));
    } finally {
      setSaving(false);
    }
  };

  /* ------------------------------------------------------------ 步骤调试 */
  const openDebug = (step: Step) => {
    if (projectId == null) {
      toast.error(t("qa.case.debugNeedProject"));
      return;
    }
    const env =
      environments.find((item) => item.id === debugEnvId) ??
      environments.find((item) => item.is_default) ??
      environments[0];
    const base = (env?.base_url ?? "").replace(/\/+$/, "");
    // 用例自己的入口页（beforeEach 的 gotoUrl）优先，没有就用环境 Base URL
    const rawGoto = (yaml || "").match(/gotoUrl:\s*['"]?([^\s'"]+)/)?.[1] ?? "";
    let pageUrl = base;
    if (rawGoto) {
      const replaced = rawGoto.replace(/\$\{BASE_URL\}/g, base);
      if (/^https?:\/\//i.test(replaced) && !/\$\{[^}]+\}/.test(replaced)) {
        pageUrl = replaced;
      } else if (base && !/\$\{[^}]+\}/.test(replaced)) {
        pageUrl = `${base}/${replaced.replace(/^\/+/, "")}`;
      }
    }
    setDebugTarget({
      projectId,
      environmentId: env?.id ?? null,
      pageUrl,
      prefix: yaml
        ? { yaml, caseIndex: step.case_index, stepNo: step.index + 1 }
        : null,
      prompt: step.text,
      stepNo: String(step.index + 1),
      caseTitle: name.trim() || featureName,
      caseName: step.case,
      featureName,
      contextKey: cid || `feature:${featureId}`,
    });
    setDebugOpen(true);
  };

  const locateLine = (line: number) => {
    const editor = document.querySelector<HTMLTextAreaElement>(
      '[data-testid="qa-yaml-editor"]',
    );
    if (editor) {
      const lines = (yaml || "").split("\n");
      const before = lines.slice(0, line - 1).join("\n").length + (line > 1 ? 1 : 0);
      const lineText = lines[line - 1] ?? "";
      editor.focus();
      editor.setSelectionRange(before, before + lineText.length);
      const lh = parseFloat(getComputedStyle(editor).lineHeight) || 18;
      editor.scrollTop = Math.max(0, (line - 3) * lh);
      return;
    }
    const node =
      document.querySelector(`[data-testid="qa-steps-scroll"] [data-line="${line}"]`) ??
      document.querySelector(`[data-line="${line}"]`);
    node?.scrollIntoView({ block: "center", behavior: "smooth" });
  };

  const simpleLineDiff = (before: string, after: string) => {
    const a = before.split("\n");
    const b = after.split("\n");
    const dp = Array.from({ length: a.length + 1 }, () =>
      new Array<number>(b.length + 1).fill(0),
    );
    for (let i = a.length - 1; i >= 0; i--) {
      for (let j = b.length - 1; j >= 0; j--) {
        dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
    const out: string[] = [];
    let i = 0;
    let j = 0;
    while (i < a.length || j < b.length) {
      if (i < a.length && j < b.length && a[i] === b[j]) {
        out.push(`  ${a[i]}`);
        i++;
        j++;
      } else if (j < b.length && (i >= a.length || dp[i][j + 1] >= dp[i + 1][j])) {
        out.push(`+ ${b[j]}`);
        j++;
      } else {
        out.push(`- ${a[i]}`);
        i++;
      }
    }
    return out.join("\n");
  };

  /* ------------------------------------------------------------ 步骤预览 */
  const rows = useMemo(() => yamlRows(yaml || "", steps), [yaml, steps]);
  const lineCount = useMemo(() => (yaml ? yaml.replace(/\n+$/, "").split("\n").length : 0), [yaml]);
  const errors = validation?.ok === false ? validation.errors : yamlErrors;
  const shownDiff =
    diff ||
    (isEdit && saved && saved.yaml !== yaml
      ? simpleLineDiff(saved.yaml || "", yaml || "")
      : null);

  const examples = [
    t("qa.case.aiExample1"),
    t("qa.case.aiExample2"),
    t("qa.case.aiExample3"),
  ];

  if (loading) {
    return (
      <Page title={t("qa.common.loading")}>
        <QaNav />
        <Hint>{t("qa.common.loading")}</Hint>
      </Page>
    );
  }

  if (error) {
    return (
      <Page title={t("qa.nav.features")}>
        <Hint tone="danger">{error}</Hint>
      </Page>
    );
  }

  return (
    <Page
      title={
        <span className="flex items-center gap-2">
          <Link
            to={featureId ? `/qa/features/${featureId}` : "/qa/features"}
            className="inline-flex items-center gap-1 text-[0.8125rem] font-normal text-muted-foreground hover:text-primary"
          >
            <ChevronLeft className="size-4" />
            {featureName || t("qa.caseEditor.backToFeature")}
          </Link>
          <span className="text-muted-foreground">/</span>
          <span className="truncate">
            {isEdit ? t("qa.case.aiDraftTitleEdit") : t("qa.case.aiDraftTitleNew")}
          </span>
        </span>
      }
      desc={isEdit ? t("qa.case.aiDraftSubtitleEdit") : t("qa.case.aiDraftSubtitleNew")}
      actions={
        <div className="flex items-center gap-2">
          {!isEdit && featureOptions.length > 0 && (
            <SearchSelect
              aria-label={t("qa.case.aiSelectFeature")}
              value={featureId}
              onChange={(v) => {
                const next = v == null ? "" : String(v);
                if (next && next !== featureId) nav(`/qa/cases/new/${next}`);
              }}
              options={featureOptions.map((f) => ({ value: f.id, label: f.name }))}
              placeholder={t("qa.case.aiSelectFeature")}
              searchPlaceholder={t("common.search")}
              className="h-[34px] w-[200px] min-w-0 max-w-full rounded-lg border border-border-strong bg-background px-2.5 text-[0.75rem] text-foreground"
            />
          )}
          <Link to={featureId ? `/qa/features/${featureId}` : "/qa/features"}>
            <Button variant="outline" size="sm" className="rounded-lg">
              <ArrowLeft className="size-3.5" />
              {t("qa.caseEditor.backToFeature")}
            </Button>
          </Link>
          <Button size="sm" className="rounded-lg" onClick={save} disabled={saving || !yaml}>
            <Save className="size-3.5" />
            {isEdit ? t("qa.case.aiSaveEdit") : t("qa.case.aiSaveNew")}
          </Button>
        </div>
      }
    >
      <QaNav />

      {draftDiffers ? (
        <div
          role="status"
          data-testid="qa-draft-differs"
          className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-warning/30 bg-warning/10 px-3 py-2 text-[0.75rem] text-warning"
        >
          <span>{t("qa.case.draftDiffers")}</span>
          <button
            type="button"
            onClick={() => void discardDraft()}
            className="rounded-md border border-warning/40 px-2 py-0.5 font-medium transition-colors hover:bg-warning/10"
          >
            {t("qa.case.discardDraft")}
          </button>
        </div>
      ) : null}

      {modelReady === false ? (
        <div className="mb-4 rounded-xl border border-warning/30 bg-warning/10 p-4 text-[0.8125rem] leading-relaxed text-foreground">
          <p className="m-0">{t("qa.case.aiModelMissing")}</p>
          <Link
            to={`/systems/${systemId}/qa?tab=config`}
            className="mt-2 inline-block font-medium text-primary hover:underline"
          >
            {t("qa.case.aiGoConfig")}
          </Link>
        </div>
      ) : null}

      <div className="grid items-start gap-4 lg:grid-cols-[200px_minmax(0,340px)_minmax(0,1fr)]">
        {systemId != null && (
          <QaCaseTree systemId={systemId} featureId={featureId} caseId={cid} />
        )}
        {/* 中：AI 对话（吸顶定高，输入框始终露在状态栏上方） */}
        <section className="flex min-h-[520px] flex-col rounded-xl border border-border bg-card shadow-sm lg:sticky lg:top-4 lg:h-[calc(100vh-240px)] lg:max-h-[820px]">
          <header className="flex items-center justify-between gap-2 border-b border-border px-4 py-3">
            <div className="flex items-center gap-2 text-[0.8125rem] font-semibold text-foreground">
              <Sparkles className="size-4 text-primary" />
              {isEdit ? t("qa.case.aiModify") : t("qa.case.aiGen")}
            </div>
            <div className="flex items-center gap-2">
              <span className="text-[0.6875rem] text-muted-foreground">
                {draftState === "saving"
                  ? t("qa.common.loading")
                  : draftState === "saved"
                    ? t("qa.case.aiDraftSavedHint")
                    : ""}
              </span>
              {messages.length > 0 && (
                <button
                  type="button"
                  onClick={clearChat}
                  title={t("qa.case.aiClearChat")}
                  className="inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-[0.6875rem] text-muted-foreground hover:bg-muted hover:text-foreground"
                >
                  <Trash2 className="size-3.5" />
                  {t("qa.case.aiClearChat")}
                </button>
              )}
            </div>
          </header>

          <div ref={chatRef} className="thin-scroll flex-1 space-y-3 overflow-y-auto px-4 py-4">
            {messages.length === 0 ? (
              <div className="pt-6 text-center">
                <div className="mx-auto mb-3 grid size-10 place-items-center rounded-full bg-primary/10 text-primary">
                  <Bot className="size-5" />
                </div>
                <p className="m-0 text-[0.8125rem] font-medium text-foreground">
                  {t("qa.case.aiEmptyHint")}
                </p>
                <p className="mt-1 text-[0.75rem] text-muted-foreground">
                  {t("qa.case.aiPrompt")}
                </p>
                <div className="mt-4 flex flex-col gap-2 text-left">
                  {examples.map((ex) => (
                    <button
                      key={ex}
                      type="button"
                      onClick={() => setInput(ex)}
                      className="rounded-lg border border-border bg-background/60 px-3 py-2 text-[0.75rem] text-muted-foreground transition-colors hover:border-primary/40 hover:text-foreground"
                    >
                      {ex}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              messages.map((m, i) => (
                <div
                  key={i}
                  className={`flex gap-2.5 ${m.role === "user" ? "flex-row-reverse" : ""}`}
                >
                  <div
                    className={`grid size-7 shrink-0 place-items-center rounded-full ${
                      m.role === "user"
                        ? "bg-primary/10 text-primary"
                        : "bg-muted text-muted-foreground"
                    }`}
                  >
                    {m.role === "user" ? <User className="size-3.5" /> : <Bot className="size-3.5" />}
                  </div>
                  <div
                    className={`max-w-[85%] whitespace-pre-wrap break-words rounded-xl px-3 py-2 text-[0.8125rem] leading-relaxed ${
                      m.role === "user"
                        ? "bg-primary text-primary-foreground"
                        : "border border-border bg-background/70 text-foreground"
                    }`}
                  >
                    {m.content || (
                      <span className="inline-flex items-center gap-1.5 text-muted-foreground">
                        <Loader2 className="size-3.5 animate-spin" />
                        {t("qa.case.aiSending")}
                      </span>
                    )}
                  </div>
                </div>
              ))
            )}
          </div>

          <footer className="border-t border-border p-3">
            {yaml && (
              <div className="mb-2 flex items-center gap-1.5">
                {(["rewrite", "append"] as const).map((m) => (
                  <button
                    key={m}
                    type="button"
                    title={t(
                      m === "rewrite" ? "qa.case.aiModeRewriteTip" : "qa.case.aiModeAppendTip",
                    )}
                    onClick={() => setMode(m)}
                    className={`rounded-md px-2 py-1 text-[0.6875rem] transition-colors ${
                      mode === m
                        ? "bg-primary/10 font-medium text-primary"
                        : "text-muted-foreground hover:bg-muted hover:text-foreground"
                    }`}
                  >
                    {t(m === "rewrite" ? "qa.case.aiModeRewrite" : "qa.case.aiModeAppend")}
                  </button>
                ))}
              </div>
            )}
            <textarea
              rows={3}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  send();
                }
              }}
              disabled={modelReady === false}
              placeholder={t("qa.case.aiPlaceholder")}
              className="w-full resize-none rounded-lg border border-border-strong bg-background px-3 py-2 text-[0.8125rem] text-foreground outline-none transition-colors placeholder:text-muted-foreground/70 focus:border-primary focus:ring-2 focus:ring-primary focus:ring-inset disabled:opacity-60"
            />
            <div className="mt-2 flex items-center justify-between gap-2">
              <span className="text-[0.6875rem] text-muted-foreground">
                {modelReady === null ? t("qa.case.aiModelChecking") : ""}
              </span>
              <div className="flex items-center gap-2">
                {yaml && mode === "append" && (
                  <button
                    type="button"
                    onClick={() => send(t("qa.case.aiContinuePrompt"), "append")}
                    disabled={busy}
                    className="text-[0.75rem] text-primary hover:underline disabled:opacity-50"
                  >
                    {t("qa.case.aiContinue")}
                  </button>
                )}
                {busy && (
                  <Button
                    size="sm"
                    variant="outline"
                    className="rounded-lg"
                    onClick={() => streamRef.current?.abort()}
                  >
                    <Square className="size-3.5" />
                    {t("qa.case.aiStop")}
                  </Button>
                )}
                <Button
                  size="sm"
                  className="rounded-lg"
                  onClick={() => send()}
                  disabled={busy || !input.trim() || modelReady === false}
                >
                  {busy ? (
                    <Loader2 className="size-3.5 animate-spin" />
                  ) : (
                    <Send className="size-3.5" />
                  )}
                  {busy ? t("qa.case.aiSending") : t("qa.case.aiSend")}
                </Button>
              </div>
            </div>
          </footer>
        </section>

        {/* 右：预览 + 元信息 */}
        <div className="flex min-w-0 flex-col gap-4">
          {/* 用例元信息 */}
          <section className="rounded-xl border border-border bg-card p-4 shadow-sm">
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="sm:col-span-2">
                <label className={labelCls} htmlFor="draft-name">
                  {t("qa.case.aiNameLabel")} <span className="text-danger">*</span>
                </label>
                <input
                  id="draft-name"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder={t("qa.caseEditor.namePlaceholder")}
                  className={fieldCls}
                />
              </div>
              <div>
                <label className={labelCls} htmlFor="draft-priority">
                  {t("qa.case.priority")}
                </label>
                <SearchSelect
                  id="draft-priority"
                  value={priority}
                  onChange={(v) => setPriority(v == null ? "" : String(v))}
                  options={[
                    { value: "", label: "—" },
                    ...PRIORITIES.map((p) => ({ value: p, label: p })),
                  ]}
                  placeholder={t("qa.case.priority")}
                  className={fieldCls}
                />
              </div>
              <div>
                <label className={labelCls} htmlFor="draft-stage">
                  {t("qa.caseEditor.stageOverride")}
                </label>
                <SearchSelect
                  id="draft-stage"
                  value={stageOverride}
                  onChange={(v) => setStageOverride(v == null ? "" : String(v))}
                  options={[
                    { value: "", label: t("qa.caseEditor.stageFollow") },
                    { value: "in_iteration", label: t("qa.caseEditor.stageIteration") },
                    { value: "released", label: t("qa.caseEditor.stageReleased") },
                  ]}
                  placeholder={t("qa.caseEditor.stageOverride")}
                  className={fieldCls}
                />
              </div>
              <div>
                <label className={labelCls} htmlFor="draft-defects">
                  {t("qa.caseEditor.defectIds")}
                </label>
                <input
                  id="draft-defects"
                  value={defectIds}
                  onChange={(e) => setDefectIds(e.target.value)}
                  placeholder={t("qa.caseEditor.defectIdsPlaceholder")}
                  className={fieldCls}
                />
              </div>
              <div>
                <label className={labelCls} htmlFor="draft-desc">
                  {t("qa.case.aiDescLabel")}
                </label>
                <input
                  id="draft-desc"
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  className={fieldCls}
                />
              </div>
              {isEdit && (
                <div className="sm:col-span-2">
                  <label className={labelCls} htmlFor="draft-note">
                    {t("qa.case.aiVersionNote")}
                  </label>
                  <input
                    id="draft-note"
                    value={changeNote}
                    onChange={(e) => setChangeNote(e.target.value)}
                    title={t("qa.case.aiVersionNoteHint")}
                    placeholder={t("qa.case.aiVersionNotePlaceholder")}
                    className={fieldCls}
                  />
                </div>
              )}
            </div>
          </section>

          {/* 步骤 / YAML 双列预览 */}
          <section className="flex min-h-[360px] min-w-0 flex-col rounded-xl border border-border bg-card shadow-sm">
            <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2.5">
              <div className="flex items-center gap-1.5 text-[0.75rem] font-medium text-foreground">
                <ListChecks className="size-4 text-primary" />
                {t("qa.case.stepsColTitle")} / {t("qa.case.yamlColTitle")}
              </div>
              <div className="flex flex-wrap items-center gap-2 text-[0.6875rem]">
                {environments.length > 0 && (
                  <div className="inline-flex items-center gap-1 text-muted-foreground">
                    <label htmlFor="qa-debug-env">{t("qa.case.debugEnv")}</label>
                    <SearchSelect
                      id="qa-debug-env"
                      data-testid="qa-debug-env"
                      value={debugEnvId ?? ""}
                      onChange={(v) => {
                        const next = v == null ? "" : String(v);
                        setDebugEnvId(next);
                        try {
                          if (projectId != null) {
                            localStorage.setItem(`qa_debug_env:${projectId}`, next);
                          }
                        } catch {
                          /* 本地记忆环境失败不影响调试 */
                        }
                      }}
                      options={environments.map((env) => ({ value: env.id, label: env.name }))}
                      placeholder={t("qa.case.debugEnv")}
                      searchPlaceholder={t("common.search")}
                      className="h-6 w-[160px] min-w-0 max-w-full rounded-md border border-border-strong bg-background px-1.5 text-[0.6875rem] text-foreground"
                    />
                  </div>
                )}
                {yaml ? (
                  <span className="rounded bg-muted/60 px-1.5 py-0.5 font-mono text-[0.6875rem] text-muted-foreground">
                    case.yaml
                  </span>
                ) : null}
                {yaml ? (
                  <span className="text-muted-foreground">{t("qa.case.aiLines", { n: lineCount })}</span>
                ) : null}
                {validating ? (
                  <span className="inline-flex items-center gap-1 text-muted-foreground">
                    <Loader2 className="size-3 animate-spin" />
                    {t("qa.case.aiValidationRunning")}
                  </span>
                ) : validation?.ok ? (
                  <span className="inline-flex items-center gap-1 text-success">
                    <CheckCircle2 className="size-3.5" />
                    {t("qa.case.aiParsedCases", { n: validation.case_count, count: validation.case_count })}
                  </span>
                ) : null}
              </div>
            </header>

            <div className="min-h-0 flex-1 p-3">
              {!yaml ? (
                <div className="grid h-full min-h-[260px] place-items-center text-center">
                  <div>
                    <Sparkles className="mx-auto mb-2 size-6 text-muted-foreground/50" />
                    <p className="m-0 text-[0.8125rem] text-muted-foreground">
                      {t("qa.case.aiNoYamlYet")}
                    </p>
                    <ol className="mx-auto mt-4 max-w-[300px] space-y-1.5 text-left text-[0.75rem] text-muted-foreground">
                      <li>1. {t("qa.case.aiDraftStep1")}</li>
                      <li>2. {t("qa.case.aiDraftStep2")}</li>
                      <li>3. {t("qa.case.aiDraftStep3")}</li>
                    </ol>
                  </div>
                </div>
              ) : (
                <QaStepYamlPanel
                  yaml={yaml}
                  steps={steps}
                  rows={rows}
                  onYamlChange={(next) => setYaml(next)}
                  onStepOptionChange={(step, patch) =>
                    setYaml((cur) => (cur ? updateStepOption(cur, steps, step, patch) : cur))
                  }
                  onDebugStep={openDebug}
                  debugDisabled={!featureId}
                />
              )}
            </div>

            {errors.length > 0 && (
              <div className="border-t border-border bg-danger/5 px-4 py-3 text-danger">
                <div className="flex items-center gap-1.5 text-[0.75rem] font-medium">
                  <XCircle className="size-3.5" />
                  {t("qa.case.yamlErrors")}
                </div>
                <ul className="mt-1.5 list-disc space-y-0.5 pl-4 text-[0.75rem]">
                  {errors.map((err, i) => {
                    const line = yamlErrorLine(yaml || "", err);
                    return (
                      <li key={i}>
                        {line != null ? (
                          <button
                            type="button"
                            data-testid={`qa-yaml-error-${i}`}
                            onClick={() => locateLine(line)}
                            className="text-left hover:underline"
                            title={t("qa.case.errorLine", { n: line })}
                          >
                            <span className="mr-1 font-mono">L{line}</span>
                            {err}
                          </button>
                        ) : (
                          err
                        )}
                      </li>
                    );
                  })}
                </ul>
              </div>
            )}

            {shownDiff && (
              <details
                open
                data-testid="qa-case-diff"
                className="border-t border-border px-4 py-2.5 text-[0.75rem]"
              >
                <summary className="cursor-pointer text-muted-foreground">
                  {t("qa.case.aiDiff")}
                </summary>
                <pre className="thin-scroll mt-2 overflow-x-auto whitespace-pre-wrap rounded-lg bg-background/60 p-2.5 font-mono text-[0.6875rem] leading-relaxed text-foreground">
                  {shownDiff}
                </pre>
              </details>
            )}
          </section>

          <div className="flex items-center justify-end gap-2">
            <Link to={featureId ? `/qa/features/${featureId}` : "/qa/features"}>
              <Button variant="outline" size="sm" className="rounded-lg">
                {t("qa.common.close")}
              </Button>
            </Link>
            <Button size="sm" className="rounded-lg" onClick={save} disabled={saving || !yaml}>
              <Save className="size-3.5" />
              {isEdit ? t("qa.case.aiSaveEdit") : t("qa.case.aiSaveNew")}
            </Button>
          </div>
        </div>
      </div>
      {debugTarget && (
        <QaDebugModal
          key={`${debugTarget.contextKey}:${debugTarget.prefix?.caseIndex ?? 0}:${debugTarget.stepNo}`}
          {...debugTarget}
          open={debugOpen}
          onHide={() => setDebugOpen(false)}
          onTerminate={() => {
            setDebugOpen(false);
            setDebugTarget(null);
          }}
        />
      )}
    </Page>
  );
}
