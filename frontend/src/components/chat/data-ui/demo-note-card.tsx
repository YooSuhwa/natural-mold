'use client'

import { SparklesIcon } from 'lucide-react'

export interface DemoNoteCardProps {
  readonly text: string
}

export function DemoNoteCard({ text }: DemoNoteCardProps) {
  return (
    <div
      className="moldy-chat-card my-2 flex max-w-xl items-start gap-2 px-3 py-3"
      data-testid="data-ui-demo-note"
    >
      <SparklesIcon className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
      <p className="text-sm leading-relaxed text-foreground">{text}</p>
    </div>
  )
}
