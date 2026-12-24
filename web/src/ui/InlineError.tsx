import { TriangleAlert } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "@/lib/utils";

/**
 * 表单 / 抽屉 / 局部区块内的失败提示（role="alert" + break-words）。
 * 默认展示在出错控件或表单底部，替代只弹全局 toast；G2D 专项 D 统一范式。
 */
export default function InlineError({
  message,
  onRetry,
  retryLabel,
  className,
}: {
  message: React.ReactNode;
  onRetry?: () => void;
  retryLabel?: string;
  className?: string;
}) {
  const { t } = useTranslation();
  if (!message) return null;
  return (
    <div
      role="alert"
      className={cn(
        "flex items-start gap-2 rounded-lg border border-danger/30 bg-danger/5 px-3 py-2 text-[0.8125rem] leading-5 text-danger",
        className,
      )}
    >
      <TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
      <span className="min-w-0 flex-1 break-words">{message}</span>
      {onRetry ? (
        <button
          type="button"
          onClick={onRetry}
          className="shrink-0 rounded-md border border-danger/30 px-2 py-0.5 text-[0.75rem] font-medium text-danger transition-colors hover:bg-danger/10"
        >
          {retryLabel ?? t("common.retry")}
        </button>
      ) : null}
    </div>
  );
}
