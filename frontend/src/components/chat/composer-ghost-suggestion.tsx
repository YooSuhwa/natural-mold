'use client'

import { useTranslations } from 'next-intl'

export function ComposerGhostSuggestion({
  text,
  onAccept,
}: {
  readonly text: string
  readonly onAccept: () => void
}) {
  const t = useTranslations('chat.followup')
  return (
    <div
      className="moldy-composer-ghost-overlay pointer-events-none"
      data-moldy-followup-ghost="true"
    >
      <button
        type="button"
        tabIndex={-1}
        onClick={onAccept}
        aria-label={t('acceptLabel', { text })}
        className="pointer-events-auto flex min-w-0 items-baseline gap-2 text-left"
      >
        <span className="truncate text-sm leading-relaxed text-muted-foreground/70">{text}</span>
        <kbd
          aria-hidden
          className="shrink-0 rounded border border-border/60 bg-muted px-1 py-0.5 font-sans moldy-ui-micro text-muted-foreground"
        >
          {t('hint')}
        </kbd>
      </button>
    </div>
  )
}
