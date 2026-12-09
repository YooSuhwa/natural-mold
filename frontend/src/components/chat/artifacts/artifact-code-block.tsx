'use client'

import { lazy, Suspense } from 'react'
import { languageForExtension } from './code-language'

const MarkdownCodeHighlighter = lazy(() => import('../markdown-code-highlighter'))

const HIGHLIGHT_MAX_LINES = 1500
const HIGHLIGHT_MAX_CHARS = 200_000

function PlainArtifactCode({ text }: { text: string }) {
  return (
    <pre className="whitespace-pre-wrap break-words font-mono text-xs leading-relaxed text-foreground">
      {text}
    </pre>
  )
}

export function ArtifactCodeBlock({
  text,
  extension,
}: {
  text: string
  extension: string | null | undefined
}) {
  const language = languageForExtension(extension)
  const tooLarge =
    text.length > HIGHLIGHT_MAX_CHARS || text.split('\n').length > HIGHLIGHT_MAX_LINES
  if (!language || tooLarge || !text) {
    return <PlainArtifactCode text={text} />
  }
  return (
    <Suspense fallback={<PlainArtifactCode text={text} />}>
      <MarkdownCodeHighlighter language={language} code={text} />
    </Suspense>
  )
}
