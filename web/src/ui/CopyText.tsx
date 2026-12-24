import { Check, Copy } from "lucide-react";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "@/lib/utils";
import { toast } from "./toast";

async function copyToClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // HTTP 部署或权限被拒时走 execCommand 降级
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.position = "fixed";
  ta.style.top = "-9999px";
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try {
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  }
  ta.remove();
  return ok;
}

/** 一次性显示、可复制的命令/密钥：左等宽文本，右复制按钮。 */
export default function CopyText({
  value,
  className,
  onCopy,
}: {
  value: string;
  className?: string;
  onCopy?: () => void;
}) {
  const { t } = useTranslation();
  const [copied, setCopied] = useState(false);
  const codeRef = useRef<HTMLElement>(null);

  const copy = async () => {
    const ok = await copyToClipboard(value);
    if (ok) {
      setCopied(true);
      onCopy?.();
      window.setTimeout(() => setCopied(false), 1500);
      return;
    }
    // 都失败时自动选中文本，并明确提示用户手动复制
    const code = codeRef.current;
    if (code) {
      const range = document.createRange();
      range.selectNodeContents(code);
      const sel = window.getSelection();
      sel?.removeAllRanges();
      sel?.addRange(range);
    }
    toast.error(t("common.copyFailed"));
  };

  return (
    <div
      className={cn(
        "flex items-start gap-2 rounded-lg border border-border bg-muted/40 px-2.5 py-2",
        className,
      )}
    >
      <code
        ref={codeRef}
        className="min-w-0 flex-1 break-all font-mono text-[0.75rem] leading-5 text-foreground"
      >
        {value}
      </code>
      <button
        type="button"
        onClick={copy}
        aria-label={copied ? t("common.copied") : t("common.copy")}
        className="relative grid size-6 shrink-0 place-items-center rounded-md text-muted-foreground transition-colors after:absolute after:-inset-2 after:content-[''] hover:bg-muted hover:text-foreground"
      >
        {copied ? (
          <Check className="size-3.5 text-success" />
        ) : (
          <Copy className="size-3.5" />
        )}
      </button>
      <span role="status" aria-live="polite" className="sr-only">
        {copied ? t("common.copied") : ""}
      </span>
    </div>
  );
}