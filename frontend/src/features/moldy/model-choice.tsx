'use client'

import { useState } from 'react'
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
}: {
  current?: string
  options: { id: string; display_name: string }[]
  selection: string
  conversation: string
  main: { main_generation: number }
  disabled: boolean
  refresh: () => Promise<unknown>
}) {
  const t = useTranslations('moldyHome')
  const [pending, setPending] = useState(false)
  const [choice, setChoice] = useState<string | null>(null)
  const [error, setError] = useState<'busyModel' | 'changed' | null>(null)
  const next = options.find((item) => item.id === choice)?.id
  async function apply() {
    if (!next || next === current || disabled || pending) return
    const scope = currentOrgScope()
    setPending(true)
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
    } catch (reason) {
      if (isOrgScopeCurrent(scope))
        setError(
          reason instanceof ApiError && reason.code === 'MOLDY_MODEL_BUSY'
            ? 'busyModel'
            : 'changed',
        )
    } finally {
      if (isOrgScopeCurrent(scope)) await refresh()
      setPending(false)
    }
  }
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2">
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
        <SelectTrigger aria-label={t('model')} className="min-w-0 max-w-full">
          <SelectValue placeholder={t('model')} />
        </SelectTrigger>
        <SelectContent>
          {options.map((item) => (
            <SelectItem key={item.id} value={item.id}>
              {item.display_name}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      {(!current || (next && next !== current)) && (
        <Button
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
