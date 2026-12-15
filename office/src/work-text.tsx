import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import "./work-text.css";

export function WorkText({ text }: { text: string }) {
  return (
    <div className="work-answer">
      <Markdown skipHtml remarkPlugins={[[remarkGfm, { singleTilde: false }]]} components={{
        img: ({alt}) => <span>{alt}</span>,
        a: ({children}) => <span>{children}</span>,
        table: ({children}) => <div className="work-table"><table>{children}</table></div>,
      }}>{text}</Markdown>
    </div>
  );
}
