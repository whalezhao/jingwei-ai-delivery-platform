import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { api } from "../api";
import { usePolling } from "../hooks/usePolling";

interface Status {
  runners: { online: number; total: number };
  queue: { running: number; queued: number };
  am: boolean;
}

/** 底部运行状态栏：轮询聚合计数；任何一次轮询失败就把连接点变红。 */
export default function StatusBar() {
  const { t } = useTranslation();
  const [s, setS] = useState<Status | null>(null);
  const [down, setDown] = useState(false);
  const aliveRef = useRef(true);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  // 页面隐藏时暂停、请求未返回不重入（见 usePolling）
  usePolling(
    async () => {
      try {
        const d = await api<Status>("/api/status");
        if (!aliveRef.current) return;
        setS(d);
        setDown(false);
      } catch {
        if (aliveRef.current) setDown(true);
      }
    },
    15000,
    { immediate: true },
  );

  return (
    <footer data-app-footer="" className="sticky bottom-0 z-[var(--z-header)] flex shrink-0 items-center overflow-x-auto whitespace-nowrap border-t border-border bg-background/90 px-3 py-2 text-[0.6875rem] text-muted-foreground backdrop-blur-xl sm:px-4 sm:py-3">
      {/* ml-auto 而不是 justify-end：内容超宽时可以正常向左滚动，不会被裁掉开头 */}
      <div className="ml-auto flex items-center gap-2 sm:gap-3">
        <span className="inline-flex shrink-0 items-center gap-1.5">
          <span
            className={`size-1.5 rounded-full ${down ? "bg-danger" : "bg-success"}`}
          />
          {down ? t("statusBar.down") : t("statusBar.ok")}
        </span>
        {s && (
          <>
            <span className="text-border">|</span>
            <span>
              {t("statusBar.runners", {
                online: s.runners.online,
                total: s.runners.total,
              })}
            </span>
            <span className="text-border">|</span>
            <span>
              {t("statusBar.queue", {
                running: s.queue.running,
                queued: s.queue.queued,
              })}
            </span>
            {s.am && (
              <>
                <span className="hidden text-border sm:inline">|</span>
                <span className="hidden sm:inline">{t("statusBar.amOn")}</span>
              </>
            )}
          </>
        )}
      </div>
    </footer>
  );
}
