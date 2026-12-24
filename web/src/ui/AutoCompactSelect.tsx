import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { api } from "../api";
import SearchSelect from "./SearchSelect";

interface LlmOptions {
  default_model: string;
  default_context_window: number;
  context_windows: Record<string, number>;
}

let cached: LlmOptions | null = null;
let inflight: Promise<LlmOptions | null> | null = null;

function loadOptions(): Promise<LlmOptions | null> {
  inflight ??= api<LlmOptions>("/api/llm/options")
    .catch(() => null)
    .then((v) => {
      cached = v;
      inflight = null;
      return v;
    });
  return inflight;
}

const PRESETS = [
  { value: "100000", label: "100K" },
  { value: "200000", label: "200K" },
  { value: "400000", label: "400K" },
  { value: "600000", label: "600K" },
  { value: "800000", label: "800K" },
  { value: "1000000", label: "1M" },
];

/** 自动压缩阈值控件：留空=继承，auto，或常见阈值（后端接受任意 >=100000 的整数）。 */
export default function AutoCompactSelect({
  value,
  onChange,
  unsetLabel,
  placeholder,
  id,
  "aria-label": ariaLabel,
  "aria-describedby": ariaDescribedBy,
  "aria-invalid": ariaInvalid,
}: {
  value: string | null | undefined;
  onChange: (value: string) => void;
  unsetLabel?: string;
  placeholder?: string;
  id?: string;
  "aria-label"?: string;
  "aria-describedby"?: string;
  "aria-invalid"?: boolean | "true" | "false";
}) {
  const { t } = useTranslation();
  const unset = unsetLabel ?? t("people.autoCompactUnset");
  const options = [
    { value: "", label: unset },
    { value: "auto", label: t("people.autoCompactAuto") },
    ...PRESETS,
  ];
  return (
    <SearchSelect
      value={value ?? ""}
      onChange={(v) => onChange(v == null ? "" : String(v))}
      options={options}
      placeholder={placeholder ?? unset}
      id={id}
      aria-label={ariaLabel}
      aria-describedby={ariaDescribedBy}
      aria-invalid={ariaInvalid}
    />
  );
}

/** 阈值超过当前模型登记窗口时返回提示文案（不拦截保存）。 */
export function useAutoCompactHint(
  value: string | null | undefined,
  model: string | null | undefined,
): string | undefined {
  const { t } = useTranslation();
  const [opts, setOpts] = useState<LlmOptions | null>(cached);
  useEffect(() => {
    if (cached) return;
    let alive = true;
    loadOptions().then((v) => {
      if (alive) setOpts(v);
    });
    return () => {
      alive = false;
    };
  }, []);
  const n = value && value !== "auto" ? Number(value) : NaN;
  if (!opts || !Number.isFinite(n)) return undefined;
  const m = model || opts.default_model;
  const contextWindow = opts.context_windows[m] ?? opts.default_context_window;
  if (n <= contextWindow) return undefined;
  return t("people.autoCompactOverflow", {
    model: m,
    window: contextWindow.toLocaleString(),
  });
}
