'use client'

import { useId, useState } from 'react'
import { useTranslations } from 'next-intl'
import { apiFetch, ApiError } from '@/lib/api/client'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'
import { Button } from '@/components/ui/button'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'

export function ModelTrigger({
  descriptionId,
  label,
  value,
  hint,
}: {
  descriptionId?: string
  label: string
  value: string
  hint: string
}) {
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <SelectTrigger
            data-model-control
            aria-label={label}
            aria-describedby={descriptionId}
            className="min-h-11 min-w-0 max-w-40 border-transparent bg-transparent px-2 hover:bg-accent dark:bg-transparent"
          />
        }
      >
        <SelectValue>
          <span className="block min-w-0 truncate">{value}</span>
        </SelectValue>
      </TooltipTrigger>
      <TooltipContent className="break-all">{hint}</TooltipContent>
    </Tooltip>
  )
}

export function MainModelChoice({
  current,
  options,
  selection,
  conversation,
  main,
  disabled,
  locked = false,
  refresh,
  onSaving,
  onChange,
}: {
  current?: string
  options: { id: string; display_name: string }[]
  selection: string
  conversation: string
  main: { main_generation: number }
  disabled: boolean
  locked?: boolean
  refresh: () => Promise<unknown>
  onSaving?: (saving: boolean) => void
  onChange?: () => void
}) {
  const t = useTranslations('moldyHome')
  const copy = useTranslations('moldyHome.access')
  const id = useId()
  const [pending, setPending] = useState(false)
  const [choice, setChoice] = useState<string | null>(null)
  const [error, setError] = useState<'busyModel' | 'changed' | null>(null)
  const candidate = options.find((item) => item.id === choice)
  const next = candidate?.id
  async function apply() {
    if (!next || next === current || disabled || locked || pending) return
    const scope = currentOrgScope()
    setPending(true)
    onSaving?.(true)
    setError(null)
    try {
      await apiFetch('/api/moldy/sessions', {
        method: 'POST',
        body: JSON.stringify({
          intent: 'select_model',
          mode: 'main',
          request_id: crypto.randomUUID(),
          expected_generation: main.main_generation,
          previous: { main, conversation_id: conversation },
          expected_selection: selection,
          model_id: next,
        }),
      })
      if (isOrgScopeCurrent(scope)) onChange?.()
    } catch (reason) {
      if (isOrgScopeCurrent(scope))
        setError(
          reason instanceof ApiError && reason.code === 'MOLDY_MODEL_BUSY'
            ? 'busyModel'
            : 'changed',
        )
    } finally {
      if (isOrgScopeCurrent(scope)) await refresh()
      onSaving?.(false)
      setPending(false)
    }
  }
  const name = options.find((item) => item.id === current)?.display_name
  return (
    <div data-model-control className="flex min-w-0 max-w-full flex-wrap items-center gap-1">
      {name && (
        <span id={id} className="sr-only">
          {copy('current', { name })}
        </span>
      )}
      {!current && (
        <p role="status" className="text-body">
          {t('chooseReplacement')}
        </p>
      )}
      <Select
        value={next ?? current ?? null}
        disabled={disabled || locked || pending}
        onValueChange={(value) => {
          setChoice(value)
          setError(null)
        }}
        items={options.map((item) => ({ value: item.id, label: item.display_name }))}
      >
        <ModelTrigger
          label={t('model')}
          descriptionId={
            [name && id, locked && id + '-lock'].filter(Boolean).join(' ') || undefined
          }
          value={candidate?.display_name ?? name ?? t('model')}
          hint={candidate?.display_name ?? name ?? t('chooseReplacement')}
        />
        <SelectContent
          side="top"
          align="start"
          alignItemWithTrigger={false}
          className="w-fit max-w-full"
        >
          {options.map((item) => (
            <SelectItem
              className="min-h-11 whitespace-normal break-all"
              key={item.id}
              value={item.id}
            >
              {item.display_name}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      {locked && (
        <p
          id={id + '-lock'}
          role="status"
          className="basis-full px-2 text-xs text-muted-foreground"
        >
          {t('busyModel')}
        </p>
      )}
      {!locked && (!current || (next && next !== current)) && (
        <Button
          type="button"
          className="min-h-11"
          variant="outline"
          disabled={!next || pending || disabled}
          onClick={() => void apply()}
        >
          {t('applyModel')}
        </Button>
      )}
      {error && (
        <p role="alert" className="text-body">
          {t(error)}
        </p>
      )}
    </div>
  )
}
