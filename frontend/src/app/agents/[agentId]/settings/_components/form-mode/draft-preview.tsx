'use client'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { usePromptEstimate } from '@/lib/hooks/use-agents'
import type { AgentUpdateRequest } from '@/lib/types'

const groups = [
  'platform',
  'builtin',
  'registered',
  'mcp',
  'connect',
  'delegation',
  'other',
] as const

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
            {t('estimate', { count: result.estimated_tokens })} {t('perChat')}
          </p>
          {result.blocks.map((block, index) => (
            <div key={`${block.origin}-${index}`}>
              <p className="font-medium">{t(`sections.${block.origin}`)}</p>
              <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-words text-xs">
                {block.text || t('empty')}
              </pre>
            </div>
          ))}
          {result.tools.length > 0 && (
            <div className="space-y-1">
              <p className="font-medium">{t('names')}</p>
              <dl className="space-y-1 text-xs">
                {groups.map((group) => {
                  const names = result.tools
                    .filter(
                      (tool) =>
                        (tool.exposure === 'connect' ? 'connect' : (tool.origin ?? 'other')) ===
                        group,
                    )
                    .map((tool) => tool.name ?? tool.key)
                  return names.length > 0 ? (
                    <div key={group}>
                      <dt className="text-muted-foreground">{t(group)}</dt>
                      <dd className="break-all">{names.join(', ')}</dd>
                    </div>
                  ) : null
                })}
              </dl>
            </div>
          )}
          {result.warnings.includes('tools_searched') && <p>{t('searched')}</p>}
          {result.warnings.includes('saved_guidance') && <p>{t('duplicate')}</p>}
          {result.warnings.includes('missing_model') && <p>{t('missingModel')}</p>}
          {result.excluded.some((item) => item.reason === 'policy') && <p>{t('policy')}</p>}
          {result.excluded.some((item) => item.reason === 'connection_unavailable') && (
            <p>{t('connection')}</p>
          )}
          {(result.excluded.some(
            (item) => !['policy', 'connection_unavailable'].includes(item.reason),
          ) ||
            result.warnings.some(
              (w) =>
                ![
                  'tools_searched',
                  'saved_guidance',
                  'missing_model',
                  'delegation_estimated',
                ].includes(w),
            )) && <p>{t('limited')}</p>}
        </div>
      )}
    </div>
  )
}
