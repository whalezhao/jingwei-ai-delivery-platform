import { Suspense, lazy, memo, useEffect, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Loader } from "./motion/loader";
import { api } from "../api";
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

function DocPreview({ reqId, doc }: { reqId: number; doc: DocMeta }) {
  const kind = previewKind(doc.filename);
  const [content, setContent] = useState<{ kind: "markdown" | "text"; text: string } | null>(null);
  const [err, setErr] = useState("");

  useEffect(() => {
    let alive = true;
    setContent(null);
    setErr("");
    if (kind !== "markdown" && kind !== "text") return;
    (async () => {
      try {
        const c = await api<{ content: string }>(`/api/requirements/${reqId}/docs/${doc.id}`);
        if (alive) setContent({ kind, text: c.content || i18n.t("docPreview.emptyFile") });
      } catch (e: any) {
        if (alive) setErr(e.message || i18n.t("docPreview.previewFailed"));
      }
    })();
    return () => {
      alive = false;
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
  if (kind === "unsupported") return <div className="md-body">{i18n.t("docPreview.unsupported")}</div>;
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
        <Markdown remarkPlugins={[remarkGfm]}>{content.text}</Markdown>
      </div>
    );
  return <pre className="txt-body">{content.text}</pre>;
}

/** 请求文档内容一次、渲染一版：props 不变时父页面的流式刷新不再重渲（避免 Markdown 重解析）。 */
export default memo(DocPreview);
