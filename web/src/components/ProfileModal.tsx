import { useEffect, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { api } from "../api";
import { useAmEnabled } from "../am";
import AvatarPicker from "./AvatarPicker";
import { Button } from "./motion/button/index";
import {
  CenterMorphModal,
  CenterMorphModalClose,
  CenterMorphModalContent,
} from "./motion/center-morph-modal";
import { Input } from "./motion/input";
import EffortSelect from "../ui/EffortSelect";
import AutoCompactSelect, { useAutoCompactHint } from "../ui/AutoCompactSelect";
import { EMAIL_PATTERN, Field, URL_PATTERN, useForm } from "../ui/form";
import { toast } from "../ui/toast";
import InlineError from "../ui/InlineError";
import { roleLabel } from "../lib/roles";

/** 登录人自己的资料（PersonOut 的前端影子） */
export interface Me {
  id: number;
  name: string;
  username: string | null;
  avatar: string | null;
  gitlab_username: string | null;
  gitlab_email: string | null;
  octo_uid: string | null;
  llm_base_url: string | null;
  llm_model: string | null;
  llm_effort: string | null;
  llm_auto_compact: string | null;
  has_llm_key: boolean;
  has_am_key: boolean;
  roles: string[];
}

const emptyProfile = {
  name: "",
  gitlab_email: "",
  avatar: "",
  llm_base_url: "",
  llm_api_key: "",
  llm_model: "",
  llm_effort: "",
  llm_auto_compact: "",
  am_user_key: "",
};

const emptyPw = { old: "", new: "", confirm: "" };

/** 个人设置：基本信息/头像 + 个人 LLM 配置 + am key + 改密码。
 *  后端门禁：只能改自己；登录名、octo 绑定、管理员标记仅管理员可改。 */
export default function ProfileModal({
  open,
  me,
  onClose,
}: {
  open: boolean;
  me: Me | null;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const amOn = useAmEnabled();
  const form = useForm(emptyProfile);
  const autoCompactHint = useAutoCompactHint(
    form.values.llm_auto_compact,
    form.values.llm_model,
  );
  const pwForm = useForm(emptyPw);
  const [pwBusy, setPwBusy] = useState(false);
  const [pwActionError, setPwActionError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{
    ok: boolean;
    text: string;
  } | null>(null);
  const dirty = form.dirty || pwForm.dirty;

  useEffect(() => {
    if (!open || !me) return;
    form.reset({
      name: me.name,
      gitlab_email: me.gitlab_email ?? "",
      avatar: me.avatar ?? "",
      llm_base_url: me.llm_base_url ?? "",
      llm_api_key: "",
      llm_model: me.llm_model ?? "",
      llm_effort: me.llm_effort ?? "",
      llm_auto_compact: me.llm_auto_compact ?? "",
      am_user_key: "",
    });
    pwForm.reset(emptyPw);
    setPwActionError(null);
    setSaveError(null);
    setTestResult(null);
    // form 的 reset 引用稳定，不随渲染变化
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, me]);

  const save = async () => {
    if (!me) return;
    setSaveError(null);
    if (
      !form.validate({
        name: { required: true, message: t("profileModal.nameRequired") },
        gitlab_email: {
          pattern: EMAIL_PATTERN,
          message: t("profileModal.emailInvalid"),
        },
        llm_base_url: {
          pattern: URL_PATTERN,
          message: t("profileModal.urlInvalid"),
        },
      })
    )
      return;
    const body: Record<string, unknown> = {
      name: form.values.name,
      gitlab_email: form.values.gitlab_email || null,
      avatar: form.values.avatar || "",
      llm_base_url: form.values.llm_base_url || null,
      llm_model: form.values.llm_model || null,
      llm_effort: form.values.llm_effort || "",
      llm_auto_compact: form.values.llm_auto_compact || "",
    };
    for (const k of ["llm_api_key", "am_user_key"] as const)
      if (form.values[k]) body[k] = form.values[k];
    setSaving(true);
    try {
      await api(`/api/people/${me.id}`, {
        method: "PUT",
        body: JSON.stringify(body),
      });
      toast.success(t("profileModal.saved"));
      window.dispatchEvent(new Event("vega-me-updated"));
      onClose();
    } catch (e: any) {
      setSaveError(e?.message || t("common.saveFailed"));
    } finally {
      setSaving(false);
    }
  };

  // 连接测试只读表单当前值，不落库；留空字段由后端回落到已保存配置
  const testLlm = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      const res = await api<{
        ok: boolean;
        latency_ms: number;
        model: string | null;
        error: string | null;
      }>("/api/llm/test", {
        method: "POST",
        body: JSON.stringify({
          llm_base_url: form.values.llm_base_url || null,
          llm_model: form.values.llm_model || null,
          llm_api_key: form.values.llm_api_key || null,
        }),
        timeoutMs: 60000,
      });
      setTestResult(
        res.ok
          ? {
              ok: true,
              text: t("profileModal.testOk", {
                ms: res.latency_ms,
                model: res.model || form.values.llm_model || "default",
              }),
            }
          : {
              ok: false,
              text: t("profileModal.testFailed", {
                error: res.error || t("profileModal.testUnknown"),
              }),
            },
      );
    } catch (e: any) {
      setTestResult({
        ok: false,
        text: t("profileModal.testFailed", { error: e.message }),
      });
    } finally {
      setTesting(false);
    }
  };

  const pwRules = {
    old: { required: true, message: t("profileModal.oldPwRequired") },
    new: {
      required: true,
      message: t("profileModal.pwMin"),
      validate: (v: string) => v.length >= 6 || t("profileModal.pwMin"),
    },
    confirm: {
      required: true,
      message: t("profileModal.confirmRequired"),
      validate: (v: string, values: typeof emptyPw) =>
        v === values.new || t("profileModal.pwMismatch"),
    },
  };

  const changePw = async () => {
    if (pwBusy) return;
    setPwActionError(null);
    if (!pwForm.validate(pwRules)) return;
    setPwBusy(true);
    try {
      await api("/api/auth/password", {
        method: "POST",
        body: JSON.stringify({ old: pwForm.values.old, new: pwForm.values.new }),
      });
      toast.success(t("profileModal.pwChanged"));
      pwForm.reset(emptyPw);
    } catch (e: any) {
      setPwActionError(e?.message || t("common.actionFailed"));
    } finally {
      setPwBusy(false);
    }
  };

  const Section = ({ children }: { children: ReactNode }) => (
    <div className="mt-1 flex items-center gap-2 text-xs text-muted-foreground">
      <span>{children}</span>
      <span className="h-px flex-1 bg-border" />
    </div>
  );

  return (
    <CenterMorphModal
      open={open}
      dirty={dirty}
      onOpenChange={(next) => {
        if (!next) onClose();
      }}
    >
      <CenterMorphModalContent
        ariaLabel={t("profileModal.title")}
        className="max-w-[560px]"
      >
        <div className="flex max-h-[86vh] flex-col">
          <h2 className="m-0 px-6 pb-1 pt-5 text-lg font-semibold tracking-[-0.01em] text-foreground">
            {t("profileModal.title")}
          </h2>
          {me ? (
            <div className="flex flex-col gap-4 overflow-y-auto px-6 py-4">
              <form
                id="profile-form"
                className="flex flex-col gap-4"
                onSubmit={(e) => {
                  e.preventDefault();
                  void save();
                }}
              >
              <Section>{t("profileModal.profileSection")}</Section>
              <Field label={t("people.avatar")}>
                <AvatarPicker
                  value={form.values.avatar}
                  onChange={(v) => form.set("avatar", v)}
                />
              </Field>
              <Input
                label={t("people.name")}
                value={form.values.name}
                onChange={(v) => form.set("name", v)}
                onBlur={() =>
                  form.validateField("name", {
                    required: true,
                    message: t("profileModal.nameRequired"),
                  })
                }
                error={form.errors.name}
                autoFocus
                classNames={{ field: "rounded-lg" }}
              />
              <Input
                type="email"
                label={t("people.gitlabEmail")}
                value={form.values.gitlab_email}
                onChange={(v) => form.set("gitlab_email", v)}
                onBlur={() =>
                  form.validateField("gitlab_email", {
                    pattern: EMAIL_PATTERN,
                    message: t("profileModal.emailInvalid"),
                  })
                }
                error={form.errors.gitlab_email}
                placeholder={t("profileModal.emailPlaceholder")}
                classNames={{ field: "rounded-lg" }}
              />
              <div className="grid gap-1.5 rounded-lg bg-muted/50 px-3 py-2 text-[0.8125rem]">
                <div className="flex justify-between gap-3">
                  <span className="text-muted-foreground">
                    {t("profileModal.loginLabel")}
                  </span>
                  <span className="truncate">
                    {me.username || "—"} · octo:{" "}
                    {me.octo_uid || t("profileModal.octoUnbound")}
                  </span>
                </div>
                <div className="flex justify-between gap-3">
                  <span className="text-muted-foreground">
                    {t("profileModal.rolesLabel")}
                  </span>
                  <span className="truncate">
                    {(me.roles || []).map((r) => roleLabel(t, r)).join(t("profileModal.roleSep")) ||
                      t("people.notSet")}
                  </span>
                </div>
              </div>

              <Section>{t("profileModal.llmSection")}</Section>
              <Input
                type="url"
                label="LLM Base URL"
                value={form.values.llm_base_url}
                onChange={(v) => form.set("llm_base_url", v)}
                onBlur={() =>
                  form.validateField("llm_base_url", {
                    pattern: URL_PATTERN,
                    message: t("profileModal.urlInvalid"),
                  })
                }
                error={form.errors.llm_base_url}
                placeholder="https://…/v1"
                classNames={{ field: "rounded-lg" }}
              />
              <Input
                label={t("profileModal.apiKeyLabel")}
                type="password"
                value={form.values.llm_api_key}
                onChange={(v) => form.set("llm_api_key", v)}
                placeholder={
                  me.has_llm_key ? t("profileModal.configuredKeep") : ""
                }
                classNames={{ field: "rounded-lg" }}
              />
              <Input
                label="LLM Model"
                value={form.values.llm_model}
                onChange={(v) => form.set("llm_model", v)}
                classNames={{ field: "rounded-lg" }}
              />
              <Field label={t("people.effort")} tip={t("people.effortTooltip")}>
                <EffortSelect
                  value={form.values.llm_effort}
                  onChange={(v) => form.set("llm_effort", v)}
                />
              </Field>
              <Field
                label={t("people.autoCompact")}
                tip={t("people.autoCompactTooltip")}
                hint={autoCompactHint}
              >
                <AutoCompactSelect
                  value={form.values.llm_auto_compact}
                  onChange={(v) => form.set("llm_auto_compact", v)}
                />
              </Field>
              <div className="flex flex-wrap items-center gap-3">
                <Button
                  variant="outline"
                  size="sm"
                  onClick={testLlm}
                  disabled={testing || !me}
                >
                  {testing
                    ? t("profileModal.testing")
                    : t("profileModal.testConn")}
                </Button>
                {testResult && (
                  <span
                    role="status"
                    className={`text-[0.8125rem] ${
                      testResult.ok ? "text-emerald-600" : "text-destructive"
                    }`}
                  >
                    {testResult.text}
                  </span>
                )}
              </div>
              {amOn && (
                <Input
                  label={t("profileModal.amKeyLabel")}
                  type="password"
                  value={form.values.am_user_key}
                  onChange={(v) => form.set("am_user_key", v)}
                  placeholder={
                    me.has_am_key ? t("profileModal.configuredKeep") : ""
                  }
                  classNames={{ field: "rounded-lg" }}
                />
              )}

              {saveError ? <InlineError message={saveError} /> : null}
              </form>

              <form
                id="pw-form"
                className="flex flex-col gap-4 border-t border-border pt-4"
                onSubmit={(e) => {
                  e.preventDefault();
                  void changePw();
                }}
              >
              <Section>{t("profileModal.pwSection")}</Section>
              <Input
                label={t("profileModal.oldPw")}
                type="password"
                value={pwForm.values.old}
                onChange={(v) => pwForm.set("old", v)}
                error={pwForm.errors.old}
                autoComplete="current-password"
                classNames={{ field: "rounded-lg" }}
              />
              <Input
                label={t("profileModal.newPw")}
                type="password"
                value={pwForm.values.new}
                onChange={(v) => pwForm.set("new", v)}
                onBlur={() => pwForm.validateField("new", pwRules.new)}
                error={pwForm.errors.new}
                autoComplete="new-password"
                classNames={{ field: "rounded-lg" }}
              />
              <Input
                label={t("profileModal.confirmPw")}
                type="password"
                value={pwForm.values.confirm}
                onChange={(v) => pwForm.set("confirm", v)}
                onBlur={() => pwForm.validateField("confirm", pwRules.confirm)}
                error={pwForm.errors.confirm}
                autoComplete="new-password"
                classNames={{ field: "rounded-lg" }}
              />
              {pwActionError ? <InlineError message={pwActionError} /> : null}
              <div>
                <Button type="submit" variant="outline" size="sm" disabled={pwBusy}>
                  {pwBusy ? t("common.saving") : t("profileModal.pwSection")}
                </Button>
              </div>
              </form>
            </div>
          ) : null}
          <div className="flex justify-end gap-2 border-t border-border px-6 py-3">
            <CenterMorphModalClose>
              <Button type="button" variant="outline" size="sm">
                {t("common.cancel")}
              </Button>
            </CenterMorphModalClose>
            <Button type="submit" form="profile-form" size="sm" disabled={saving}>
              {saving ? t("common.saving") : t("profileModal.save")}
            </Button>
          </div>
        </div>
      </CenterMorphModalContent>
    </CenterMorphModal>
  );
}