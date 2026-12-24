import { RefreshCw, TriangleAlert } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/motion/button";
import { cn } from "@/lib/utils";

/** 统一的加载失败态：标题 + 提示/错误信息 + 可选重试按钮。 */
export default function ErrorState({
  message,
  onRetry,
  className,
}: {
  message?: string | null;
  onRetry?: () => void;
  className?: string;
}) {
  const { t } = useTranslation();
  return (
    <div
      role="alert"
      className={cn(
        "flex flex-col items-center justify-center gap-3 rounded-xl border border-danger/25 bg-danger/5 px-4 py-8 text-center sm:py-10",
        className,
      )}
    >
      <div className="flex items-center gap-2 text-sm font-medium text-danger">
        <TriangleAlert className="size-4 shrink-0" aria-hidden="true" />
        <span>{t("common.loadFailed")}</span>
      </div>
      <p className="max-w-[420px] break-words text-[0.8125rem] leading-relaxed text-muted-foreground">
        {message || t("common.loadFailedHint")}
      </p>
      {onRetry ? (
        <Button variant="outline" size="sm" className="rounded-lg" onClick={onRetry}>
          <RefreshCw className="size-3.5" aria-hidden="true" />
          {t("common.retry")}
        </Button>
      ) : null}
    </div>
  );
}
