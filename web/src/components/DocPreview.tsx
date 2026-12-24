import { Suspense, lazy, memo, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Loader } from "./motion/loader";
import { api, downloadApiFile } from "../api";
import i18n from "../i18n";

/**
 * 需求文档预览：按扩展名分派 Markdown / 纯文本 / docx（docx-preview）。
 * docx 预览保留页面排版，复杂排版以下载后的原文件为准。
 */

export interface DocMeta {
  id: number;
  filename: string;
  version?: number;
}

type PreviewKind = "markdown" | "text" | "docx" | "unsupported";

// 扩展点：pptx / pdf 等新格式在此登记后，在下方渲染分派里接对应渲染器（pdf 可用浏览器原生预览）。
const PREVIEW_KIND: Record<string, PreviewKind> = {
  md: "markdown",
  markdown: "markdown",
  txt: "text",
  docx: "docx",
};

function previewKind(filename: string): PreviewKind {
  const ext = filename.toLowerCase().split(".").pop() || "";
  return PREVIEW_KIND[ext] || "unsupported";
}

const DocxRenderer = lazy(() => import("./DocxRenderer"));
const MarkdownBody = lazy(() => import("./MarkdownBody"));

function DocPreview({ reqId, doc }: { reqId: number; doc: DocMeta }) {
  const { t } = useTranslation();
  const kind = previewKind(doc.filename);
  const [content, setContent] = useState<{ kind: "markdown" | "text"; text: string } | null>(null);
  const [err, setErr] = useState("");
  const [downloading, setDownloading] = useState(false);
  const [dlErr, setDlErr] = useState("");

  useEffect(() => {
    let alive = true;
    const ac = new AbortController();
    setContent(null);
    setErr("");
    setDlErr("");
    setDownloading(false);
    if (kind !== "markdown" && kind !== "text") return;
    (async () => {
      try {
        const c = await api<{ content: string }>(`/api/requirements/${reqId}/docs/${doc.id}`, {
          signal: ac.signal,
        });
        if (alive && !ac.signal.aborted)
          setContent({ kind, text: c.content || i18n.t("docPreview.emptyFile") });
      } catch (e: any) {
        if (alive && !ac.signal.aborted) setErr(e.message || i18n.t("docPreview.previewFailed"));
      }
    })();
    return () => {
      alive = false;
      ac.abort();
    };
  }, [reqId, doc.id, doc.filename, kind]);

  if (kind === "docx") {
    return (
      <Suspense
        fallback={
          <div className="p-6">
            <Loader size={24} />
          </div>
        }
      >
        <DocxRenderer
          key={`${reqId}:${doc.id}:${doc.filename}`}
          url={`/api/requirements/${reqId}/docs/${doc.id}/download`}
        />
      </Suspense>
    );
  }
  const download = async () => {
    if (downloading) return;
    setDownloading(true);
    setDlErr("");
    try {
      await downloadApiFile(
        `/api/requirements/${reqId}/docs/${doc.id}/download`,
        doc.filename,
      );
    } catch (e: any) {
      setDlErr(e?.message || i18n.t("docPreview.previewFailed"));
    } finally {
      setDownloading(false);
    }
  };
  if (kind === "unsupported") {
    return (
      <div className="md-body">
        <p className="m-0">{t("docPreview.unsupported")}</p>
        <a
          href={`/api/requirements/${reqId}/docs/${doc.id}/download`}
          onClick={(e) => {
            e.preventDefault();
            void download();
          }}
          aria-disabled={downloading}
          className="mt-2 inline-block text-primary hover:underline"
        >
          {downloading ? t("docPreview.downloading") : t("docPreview.downloadOriginal")}
        </a>
        {dlErr ? (
          <div role="alert" className="mt-1 text-sm text-destructive">
            {dlErr}
          </div>
        ) : null}
      </div>
    );
  }
  if (err) return <div className="md-body">{err}</div>;
  if (content === null)
    return (
      <div className="p-6">
        <Loader size={24} />
      </div>
    );
  if (content.kind === "markdown")
    return (
      <div className="md-body">
        <Suspense fallback={null}>
        <MarkdownBody>{content.text}</MarkdownBody>
      </Suspense>
      </div>
    );
  return <pre className="txt-body">{content.text}</pre>;
}

/** 请求文档内容一次、渲染一版：props 不变时父页面的流式刷新不再重渲（避免 Markdown 重解析）。
 *  组件内 useTranslation() 订阅语言：切换语言仍会经 context 重渲文案，不被 memo 挡住。 */
export default memo(DocPreview);
