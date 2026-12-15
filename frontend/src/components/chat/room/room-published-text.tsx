import { memo } from 'react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

// Published work is already authorized as text. Keep destinations visible
// without opening links, fetching media, or running embedded diagrams.
export const RoomPublishedText = memo(function RoomPublishedText({ text }: { text: string }) {
  return (
    <div className="min-w-0 space-y-2 wrap-anywhere [&_h1]:font-semibold [&_h2]:font-semibold [&_h3]:font-semibold [&_ol]:list-decimal [&_ol]:ps-5 [&_p]:whitespace-pre-wrap [&_pre]:overflow-x-auto [&_ul]:list-disc [&_ul]:ps-5">
      <Markdown
        remarkPlugins={[[remarkGfm, { singleTilde: false }]]}
        components={{
          a: ({ href, children }) => (
            <span>
              {children}
              {href && href !== children && (
                <span className="text-muted-foreground"> ({href})</span>
              )}
            </span>
          ),
          img: ({ alt, src }) => <span>{[alt, src].filter(Boolean).join(' · ')}</span>,
          table: ({ children }) => (
            <div className="max-w-full overflow-x-auto">
              <table className="w-full border-collapse text-start [&_td]:border [&_td]:px-2 [&_td]:py-1 [&_th]:border [&_th]:bg-muted [&_th]:px-2 [&_th]:py-1 [&_th]:text-start">
                {children}
              </table>
            </div>
          ),
        }}
      >
        {text}
      </Markdown>
    </div>
  )
})
