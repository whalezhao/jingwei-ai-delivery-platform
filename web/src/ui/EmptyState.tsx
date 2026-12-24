import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

/** 列表空态：区分「首次没有数据」与「筛选/搜索无结果」，可带主操作按钮。 */
export default function EmptyState({
  title,
  description,
  action,
  className,
}: {
  title: ReactNode;
  description?: ReactNode;
  action?: ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center gap-1.5 px-4 py-4 text-center",
        className,
      )}
    >
      <div className="text-[0.8125rem] font-medium text-foreground">{title}</div>
      {description ? (
        <div className="max-w-[440px] break-words text-[0.75rem] leading-5 text-muted-foreground">
          {description}
        </div>
      ) : null}
      {action ? <div className="mt-1">{action}</div> : null}
    </div>
  );
}
