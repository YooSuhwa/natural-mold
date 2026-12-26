'use client'

import Link from 'next/link'
import { useTranslations } from 'next-intl'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { Input } from '@/components/ui/input'
import { useAgents } from '@/lib/hooks/use-agents'
import type { Model, ModelKind } from '@/lib/types/model'
import { perMillionToTokenPrice, tokenPriceToPerMillion } from './model-format'

type CatalogItem = Pick<
  Model,
  'id' | 'kind' | 'is_visible' | 'retires_on' | 'display_name' | 'provider'
>
type Pricing = Pick<
  Model,
  'cost_per_cache_read_token' | 'cost_per_cache_write_token' | 'retires_on' | 'successor_model_id'
>

export function lifecycleDraftFor(model: Pricing | null) {
  return {
    readPrice: String(tokenPriceToPerMillion(model?.cost_per_cache_read_token)),
    writePrice: String(tokenPriceToPerMillion(model?.cost_per_cache_write_token)),
    retirement: model?.retires_on ?? '',
    successor: model?.successor_model_id ?? '',
  }
}

type Draft = ReturnType<typeof lifecycleDraftFor>

function cacheTokenPrice(value: string) {
  const price = perMillionToTokenPrice(value)
  return price === null ? null : Number(price.toFixed(8))
}

function validCachePrice(value: string) {
  const amount = Number(value)
  return amount >= 0 && amount < 10_000_000_000 && amount === Number(amount.toFixed(2))
}

export function modelLifecycle(
  id: string | undefined,
  models: readonly CatalogItem[],
  kind: ModelKind,
  draft: Draft,
) {
  const { readPrice, writePrice, retirement, successor } = draft
  const isEmbedding = kind === 'embedding'
  const today = new Date().toISOString().slice(0, 10)
  const replacements = models.filter(
    (item) =>
      item.id !== id &&
      item.kind === 'chat' &&
      item.is_visible &&
      (!item.retires_on || item.retires_on > (retirement > today ? retirement : today)),
  )
  const needsReplacement =
    !isEmbedding && successor !== '' && !replacements.some((item) => item.id === successor)
  return {
    valid: !needsReplacement && [readPrice, writePrice].every(validCachePrice),
    fields: { id, draft, replacements, isEmbedding, needsReplacement },
    payload: {
      cost_per_cache_read_token: cacheTokenPrice(readPrice),
      cost_per_cache_write_token: cacheTokenPrice(writePrice),
      retires_on: retirement || null,
      successor_model_id: isEmbedding ? null : successor || null,
    },
  }
}

export function ModelLifecycleFields({
  id,
  draft,
  replacements,
  isEmbedding,
  needsReplacement,
  onChange,
}: ReturnType<typeof modelLifecycle>['fields'] & { onChange: (draft: Draft) => void }) {
  const te = useTranslations('model.editDialog')
  const { readPrice, writePrice, retirement, successor } = draft
  const replacement = replacements.find((item) => item.id === successor)
  return (
    <>
      <div className="grid grid-cols-2 gap-3">
        <div className="space-y-1.5">
          <label htmlFor="e-cache-read" className="text-xs font-medium">
            {te('fields.cacheRead')}
          </label>
          <Input
            id="e-cache-read"
            type="number"
            step="0.01"
            min="0"
            value={readPrice}
            onChange={(e) => onChange({ ...draft, readPrice: e.target.value })}
          />
        </div>
        <div className="space-y-1.5">
          <label htmlFor="e-cache-write" className="text-xs font-medium">
            {te('fields.cacheWrite')}
          </label>
          <Input
            id="e-cache-write"
            type="number"
            step="0.01"
            min="0"
            value={writePrice}
            onChange={(e) => onChange({ ...draft, writePrice: e.target.value })}
          />
        </div>
      </div>

      <div className="grid grid-cols-1 gap-3">
        <div className="space-y-1.5">
          <label htmlFor="e-retirement" className="text-xs font-medium">
            {te('fields.retirement')}
          </label>
          <Input
            id="e-retirement"
            type="date"
            value={retirement}
            onChange={(e) => onChange({ ...draft, retirement: e.target.value })}
          />
        </div>
        {!isEmbedding && (
          <div className="min-w-0 space-y-1.5">
            <label htmlFor="e-successor" className="text-xs font-medium">
              {te('fields.successor')}
            </label>
            <select
              id="e-successor"
              aria-describedby={replacement ? 'e-successor-summary' : undefined}
              className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
              value={successor}
              onChange={(e) => onChange({ ...draft, successor: e.target.value })}
            >
              <option value="">{te('fields.noSuccessor')}</option>
              {needsReplacement && (
                <option value={successor} disabled>
                  {te('fields.unavailable')}
                </option>
              )}
              {replacements.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.display_name} · {item.provider}
                </option>
              ))}
            </select>
            {replacement && (
              <p
                id="e-successor-summary"
                className="text-xs text-muted-foreground [overflow-wrap:anywhere]"
              >
                {`${retirement ? `${retirement} → ` : ''}${replacement.display_name} · ${replacement.provider}`}
              </p>
            )}
          </div>
        )}
      </div>
      {!isEmbedding && (
        <p className="text-xs text-muted-foreground">{te('fields.retirementHint')}</p>
      )}
      {!isEmbedding && retirement && id && <RetiringAgents modelId={id} />}
    </>
  )
}

function RetiringAgents({ modelId }: { modelId: string }) {
  const t = useTranslations('model.editDialog')
  const agents = useAgents()
  if (agents.isError) {
    return <ApiErrorState error={agents.error} onRetry={() => void agents.refetch()} />
  }
  const affected = agents.data?.filter(
    (agent) =>
      (!agent.my_permissions || agent.my_permissions.includes('can_view_config')) &&
      (agent.model?.id === modelId || agent.model_fallback_ids?.includes(modelId)),
  )
  if (!affected?.length) return null
  return (
    <section className="space-y-2">
      <h3 className="text-xs font-medium">{t('migrationTargets')}</h3>
      <ul className="max-h-36 space-y-1 overflow-auto">
        {affected.map((agent) => (
          <li key={agent.id}>
            <Link
              prefetch={false}
              href={`/agents/${agent.id}/settings`}
              className="text-sm text-foreground underline underline-offset-4 [overflow-wrap:anywhere]"
            >
              {agent.name}
            </Link>
          </li>
        ))}
      </ul>
    </section>
  )
}
