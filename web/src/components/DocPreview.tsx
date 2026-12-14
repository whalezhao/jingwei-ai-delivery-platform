import { memo, useEffect, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Loader } from "./motion/loader";
import { api } from "../api";
import i18n from "../i18n";

/**
 * 需求文档预览：md 渲染 / txt 原文 / docx 前端转 html（mammoth）。
 * docx 预览是尽力而为——复杂排版以下载后的原文件为准。
 */

export interface DocMeta {
  id: number;
  filename: string;
  version?: number;
}

function DocPreview({ reqId, doc }: { reqId: number; doc: DocMeta }) {
  const [md, setMd] = useState<string | null>(null);
  const [html, setHtml] = useState<string | null>(null);
  const [text, setText] = useState<string | null>(null);
  const [err, setErr] = useState("");

  useEffect(() => {
    let alive = true;
    setMd(null);
    setHtml(null);
    setText(null);
    setErr("");
    (async () => {
      try {
        if (/\.(md|markdown)$/i.test(doc.filename)) {
          const c = await api<{ content: string }>(`/api/requirements/${reqId}/docs/${doc.id}`);
          if (alive) setMd(c.content || i18n.t("docPreview.emptyFile"));
        } else if (/\.txt$/i.test(doc.filename)) {
          const c = await api<{ content: string }>(`/api/requirements/${reqId}/docs/${doc.id}`);
          if (alive) setText(c.content || i18n.t("docPreview.emptyFile"));
        } else {
          // docx：取原始字节 → mammoth 转 html
          const token = localStorage.getItem("vega_token") || "";
          const r = await fetch(`/api/requirements/${reqId}/docs/${doc.id}/download`, {
            headers: { Authorization: `Bearer ${token}` },
          });
          if (!r.ok) throw new Error(i18n.t("docPreview.downloadFailed", { status: r.status }));
          const buf = await r.arrayBuffer();
          const mammoth = await import("mammoth/mammoth.browser");
          const out = await mammoth.convertToHtml({ arrayBuffer: buf });
          if (alive) setHtml(out.value || i18n.t("docPreview.docxNoText"));
        }
      } catch (e: any) {
        if (alive) setErr(e.message || i18n.t("docPreview.previewFailed"));
      }
    })();
    return () => {
      alive = false;
    };
  }, [reqId, doc.id, doc.filename]);

  if (err) return <div className="md-body">{err}</div>;
  if (md === null && html === null && text === null)
    return (
      <div className="p-6">
        <Loader size={24} />
      </div>
    );
  if (md !== null) return (
    <div className="md-body">
      <Markdown remarkPlugins={[remarkGfm]}>{md}</Markdown>
    </div>
  );
  if (html !== null) return <div className="md-body docx-body" dangerouslySetInnerHTML={{ __html: html }} />;
  return (
    <pre className="txt-body">{text}</pre>
  );
}

/** 请求文档内容一次、渲染一版：props 不变时父页面的流式刷新不再重渲（避免 Markdown 重解析）。 */
export default memo(DocPreview);
