'use client'
import { useNewDocumentChat } from '@/lib/hooks/use-chat-document'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import type { ArtifactSummary } from '@/lib/types'

export function DocumentVersionActions({
  selected,
  items,
  comparison,
  setComparison,
  allowNew,
}: {
  selected: ArtifactSummary
  items: readonly Pick<ArtifactSummary, 'version_id' | 'version_number'>[]
  comparison: string
  setComparison: (v: string) => void
  allowNew: boolean
}) {
  const t = useTranslations('chat.documentRevision')
  const start = useNewDocumentChat(selected)
  return (
    <>
      {items.length > 1 && (
        <select
          aria-label={t('compare')}
          className="h-8 rounded-md border bg-background px-2 text-sm"
          value={comparison}
          onChange={(e) => setComparison(e.target.value)}
        >
          <option value="">{t('compare')}</option>
          {items
            .filter((v) => v.version_id !== selected.version_id)
            .map((v) => (
              <option value={v.version_id} key={v.version_id}>
                {t('number', { number: v.version_number })}
              </option>
            ))}
        </select>
      )}
      {allowNew && selected.agent_id && (
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={start.isPending}
          onClick={() => start.mutate()}
        >
          {t('newChat')}
        </Button>
      )}
      {start.isError && <span role="alert">{t('newChatError')}</span>}
    </>
  )
}
