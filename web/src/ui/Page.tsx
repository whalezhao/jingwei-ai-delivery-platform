import { useEffect, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "../lib/utils";

/** 统一页面骨架：标题 / 说明 / 右侧动作 + 内容区。 */
export default function Page({
  title,
  desc,
  actions,
  headerClassName,
  className,
  fit = false,
  children,
}: {
  title: ReactNode;
  desc?: ReactNode;
  actions?: ReactNode;
  /** Override the header row spacing (default mb-4). */
  headerClassName?: string;
  /** 追加到 section 上（例如让整页在壳层滚动区里撑满高度）。 */
  className?: string;
  /**
   * 一屏模式：页面本身不随内容撑出壳层滚动条，内部面板各自 flex 分配剩余高度并独立滚动。
   * 适合左右分栏（如任务详情）或单表/双表并排（如槽位池）。
   */
  fit?: boolean;
  children?: ReactNode;
}) {
  const { i18n } = useTranslation();
  const titleText = typeof title === "string" || typeof title === "number" ? String(title) : "";

  useEffect(() => {
    if (!titleText) return;
    document.title = `${titleText} – ${i18n.t("app.brand")}`;
  }, [titleText, i18n, i18n.language]);

  return (
    <section
      className={cn(
        "px-4 py-4 sm:px-6 sm:py-5",
        fit &&
          "flex min-h-0 flex-1 flex-col overflow-hidden max-lg:overflow-visible max-lg:[flex:none]",
        className,
      )}
    >
      <header
        className={cn(
          "flex flex-wrap items-end justify-between gap-3",
          fit ? "mb-3 shrink-0" : "mb-4",
          headerClassName,
        )}
      >
        <div className="min-w-0">
          <h1 className="m-0 text-[1.3125rem] font-semibold leading-tight tracking-[-0.02em] text-foreground">
            {title}
          </h1>
          {desc ? (
            <p className="mt-1 max-w-[760px] text-[0.8125rem] leading-relaxed text-muted-foreground">
              {desc}
            </p>
          ) : null}
        </div>
        {actions ? (
          <div data-print-hide="" className="flex shrink-0 items-center gap-2">
            {actions}
          </div>
        ) : null}
      </header>
      {children}
    </section>
  );
}
