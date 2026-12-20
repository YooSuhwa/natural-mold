'use client'

import { useId, useState } from 'react'
import { useTranslations } from 'next-intl'
import { apiFetch, ApiError } from '@/lib/api/client'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'
import { Button } from '@/components/ui/button'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'

export function MainModelChoice({
  current,
  options,
  selection,
  conversation,
  main,
  disabled,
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
  const next = options.find((item) => item.id === choice)?.id
  async function apply() {
    if (!next || next === current || disabled || pending) return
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
    <div className="flex min-w-0 max-w-full flex-wrap items-center gap-1">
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
        disabled={disabled || pending}
        onValueChange={(value) => {
          setChoice(value)
          setError(null)
        }}
        items={options.map((item) => ({ value: item.id, label: item.display_name }))}
      >
        <SelectTrigger
          aria-label={t('model')}
          aria-describedby={name ? id : undefined}
          className="min-h-11 min-w-0 max-w-40 border-transparent bg-transparent px-2 hover:bg-accent dark:bg-transparent"
        >
          <SelectValue placeholder={t('model')} />
        </SelectTrigger>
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
      {(!current || (next && next !== current)) && (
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
