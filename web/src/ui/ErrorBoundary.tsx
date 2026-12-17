import { Component, type ErrorInfo, type ReactNode } from "react";
import { RefreshCw, TriangleAlert } from "lucide-react";
import i18n from "../i18n";
import { Button } from "../components/motion/button";
import { cn } from "@/lib/utils";

/** 路由级渲染错误兜底：展示标题/提示 + 重试 + 回工作台，切页时由调用方 key 重置。 */
export default class ErrorBoundary extends Component<
  { children: ReactNode; className?: string },
  { hasError: boolean }
> {
  state = { hasError: false };

  static getDerivedStateFromError() {
    return { hasError: true };
  }

  private onLanguageChanged = () => this.forceUpdate();

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("ErrorBoundary caught a render error", error, info);
  }

  componentDidMount() {
    i18n.on("languageChanged", this.onLanguageChanged);
  }

  componentWillUnmount() {
    i18n.off("languageChanged", this.onLanguageChanged);
  }

  render() {
    if (!this.state.hasError) return this.props.children;
    const homeHref = (window as any).VEGA_HASH_ROUTER ? "#/workbench" : "/workbench";
    return (
      <div
        role="alert"
        className={cn(
          "flex flex-col items-center justify-center gap-3 px-4 py-16 text-center",
          this.props.className,
        )}
      >
        <TriangleAlert className="size-6 text-danger" aria-hidden="true" />
        <div className="text-base font-semibold text-foreground">
          {i18n.t("errors.boundaryTitle")}
        </div>
        <p className="m-0 max-w-[420px] text-[13px] leading-relaxed text-muted-foreground">
          {i18n.t("errors.boundaryHint")}
        </p>
        <div className="mt-1 flex items-center gap-2">
          <Button
            variant="outline"
            size="sm"
            className="rounded-lg"
            onClick={() => this.setState({ hasError: false })}
          >
            <RefreshCw className="size-3.5" aria-hidden="true" />
            {i18n.t("common.retry")}
          </Button>
          <a
            href={homeHref}
            className="inline-flex h-8 items-center rounded-lg bg-primary px-3 text-xs font-medium text-primary-foreground transition-colors hover:bg-primary/90"
          >
            {i18n.t("common.backHome")}
          </a>
        </div>
      </div>
    );
  }
}
