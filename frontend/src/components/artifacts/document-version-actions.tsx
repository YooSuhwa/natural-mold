'use client'
import { useRouter } from 'next/navigation'
import { useMutation } from '@tanstack/react-query'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { conversationsApi } from '@/lib/api/conversations'
import type { ArtifactSummary } from '@/lib/types'
import type { VersionResult } from '@/lib/api/artifacts'

export function DocumentVersionActions({
  selected,
  items,
  comparison,
  setComparison,
  allowNew,
}: {
  selected: ArtifactSummary
  items: VersionResult[]
  comparison: string
  setComparison: (v: string) => void
  allowNew: boolean
}) {
  const t = useTranslations('chat.documentRevision')
  const router = useRouter()
  const start = useMutation({
    mutationFn: async () => {
      const agent = selected.agent_id
      if (!agent) return
      const chat = await conversationsApi.create(agent)
      sessionStorage.setItem(
        'document:' + chat.id,
        JSON.stringify({ kind: 'artifact', id: selected.id, version_id: selected.version_id }),
      )
      router.push('/agents/' + agent + '/conversations/' + chat.id)
    },
  })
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
      {start.isError && <span role="alert">{t('error')}</span>}
    </>
  )
}
