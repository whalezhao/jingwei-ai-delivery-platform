import { useEffect, useRef, useState } from "react";
import { renderAsync } from "docx-preview";
import { Loader } from "./motion/loader";
import i18n from "../i18n";

/**
 * docx 预览：保留 Word 页面宽度做连续排版（分页估算易把整页块推错页），
 * 容器比页面窄时用 zoom 等比缩小，宽屏下按原尺寸居中。
 */
export default function DocxRenderer({ url }: { url: string }) {
  const hostRef = useRef<HTMLDivElement>(null);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [err, setErr] = useState("");

  useEffect(() => {
    let alive = true;
    const ac = new AbortController();
    let ro: ResizeObserver | null = null;
    const host = hostRef.current;
    if (!host) return;
    host.innerHTML = "";
    setState("loading");
    setErr("");
    (async () => {
      try {
        const token = localStorage.getItem("vega_token") || "";
        const r = await fetch(url, {
          headers: { Authorization: `Bearer ${token}` },
          signal: ac.signal,
        });
        if (!r.ok) throw new Error(i18n.t("docPreview.downloadFailed", { status: r.status }));
        const buf = await r.arrayBuffer();
        await renderAsync(buf, host, undefined, {
          ignoreWidth: false,
          ignoreHeight: true,
          breakPages: false,
          renderHeaders: true,
          renderFooters: true,
        });
        if (!alive || ac.signal.aborted) {
          host.innerHTML = "";
          return;
        }
        const wrapper = host.querySelector<HTMLElement>(".docx-wrapper");
        const page = host.querySelector<HTMLElement>(".docx-wrapper > section.docx");
        if (!wrapper || !page) throw new Error(i18n.t("docPreview.docxNoText"));
        const pageW = page.getBoundingClientRect().width;
        const fit = () => {
          wrapper.style.zoom = String(Math.min(1, host.clientWidth / pageW));
        };
        fit();
        ro = new ResizeObserver(fit);
        ro.observe(host);
        setState("ready");
      } catch (e: any) {
        if (ac.signal.aborted) return;
        host.innerHTML = "";
        if (alive) {
          setErr(e.message || i18n.t("docPreview.previewFailed"));
          setState("error");
        }
      }
    })();
    return () => {
      alive = false;
      ac.abort();
      ro?.disconnect();
      host.innerHTML = "";
    };
  }, [url]);

  return (
    <div className="docx-body">
      <div ref={hostRef} style={{ visibility: state === "ready" ? "visible" : "hidden" }} />
      {state === "loading" && (
        <div className="p-6">
          <Loader size={24} />
        </div>
      )}
      {state === "error" && <div className="md-body">{err}</div>}
    </div>
  );
}
