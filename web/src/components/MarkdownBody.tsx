import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";

/** 懒加载的 Markdown 正文渲染：仅在页面确实展示 markdown 时再拉 vendor-markdown。 */
export default function MarkdownBody({ children }: { children: string }) {
  return <Markdown remarkPlugins={[remarkGfm]}>{children}</Markdown>;
}
