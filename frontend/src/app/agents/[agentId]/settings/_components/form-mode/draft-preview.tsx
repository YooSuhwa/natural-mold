'use client'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { usePromptEstimate } from '@/lib/hooks/use-agents'
import type { AgentUpdateRequest } from '@/lib/types'

export function DraftPreview({ agentId, draft }: { agentId: string; draft: AgentUpdateRequest }) {
  const t = useTranslations('agent.settings.draftPreview')
  const preview = usePromptEstimate(agentId, draft)
  const current = JSON.stringify(preview.variables) === JSON.stringify(draft)
  const result = current ? preview.data : undefined
  return (
    <div className="space-y-2">
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={preview.isPending}
        onClick={() => preview.mutate(draft)}
      >
        {t(preview.isPending ? 'loading' : 'title')}
      </Button>
      {current && preview.isError && (
        <ApiErrorState error={preview.error} onRetry={() => preview.mutate(draft)} />
      )}
      {result && (
        <div className="moldy-muted-panel space-y-2 p-3 text-sm" aria-live="polite">
          <p className="text-xs text-muted-foreground">
            {t('estimate', { count: result.estimated_tokens })}
          </p>
          {result.blocks.map((block) => (
            <div key={block.origin}>
              <p className="font-medium">{t(block.origin)}</p>
              <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-words text-xs">
                {block.text || t('empty')}
              </pre>
            </div>
          ))}
          {result.tools.length > 0 && (
            <p className="break-words text-xs">
              {t('names', { names: result.tools.map((tool) => tool.key).join(', ') })}
            </p>
          )}
          {result.warnings.includes('saved_guidance') && <p>{t('duplicate')}</p>}
          {(result.excluded.length > 0 || result.warnings.some((w) => w !== 'saved_guidance')) && (
            <p>{t('limited')}</p>
          )}
        </div>
      )}
    </div>
  )
}
