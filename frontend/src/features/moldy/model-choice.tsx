'use client'

import { useId, useLayoutEffect, useRef, useState, type Ref } from 'react'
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
  trigger,
  label,
  value,
  hint,
}: {
  descriptionId?: string
  trigger?: Ref<HTMLButtonElement>
  label: string
  value: string
  hint: string
}) {
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <SelectTrigger
            ref={trigger}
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
  candidate,
  choose,
  current,
  options,
  selection,
  conversation,
  main,
  disabled,
  busyReasonId,
  refresh,
  onSaving,
  onChange,
}: {
  candidate?: { id: string; display_name: string }
  choose: (id: string | null) => void
  current?: string
  options: { id: string; display_name: string }[]
  selection: string
  conversation: string
  main: { main_generation: number }
  disabled: boolean
  busyReasonId?: string
  refresh: () => Promise<unknown>
  onSaving?: (saving: boolean) => void
  onChange?: () => void
}) {
  const t = useTranslations('moldyHome')
  const copy = useTranslations('moldyHome.access')
  const id = useId()
  const locked = !!busyReasonId
  const [pending, setPending] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  const [error, setError] = useState<'busyModel' | 'changed' | null>(null)
  const next = candidate?.id
  useLayoutEffect(() => {
    if (!next) return
    const column = trigger.current?.closest<HTMLElement>('[data-moldy-composer-column]')
    if (!column) return
    const reveal = () => {
      const send = column.querySelector('[data-main-send]')?.getBoundingClientRect()
      if (!send) return
      const bounds = column.getBoundingClientRect()
      if (send.bottom > bounds.bottom) column.scrollTop += send.bottom - bounds.bottom + 4
    }
    reveal()
    const resize = new ResizeObserver(reveal)
    resize.observe(column)
    return () => resize.disconnect()
  }, [next])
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
    <>
      {name && !candidate && (
        <span id={id} className="sr-only">
          {copy('current', { name })}
        </span>
      )}
      <Select
        value={next ?? current ?? null}
        disabled={disabled || locked || pending}
        onValueChange={(value) => {
          choose(value)
          setError(null)
        }}
        items={options.map((item) => ({ value: item.id, label: item.display_name }))}
      >
        <ModelTrigger
          trigger={trigger}
          label={t('model')}
          descriptionId={[name && id, busyReasonId].filter(Boolean).join(' ') || undefined}
          value={candidate?.display_name ?? name ?? t('model')}
          hint={candidate?.display_name ?? name ?? t('chooseReplacement')}
        />
        <SelectContent
          side="top"
          align="start"
          alignItemWithTrigger={false}
          className="w-fit max-w-full data-closed:hidden"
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
      {!locked && (!current || candidate) && (
        <div
          data-model-review
          className="order-last flex min-w-0 basis-full flex-wrap items-center gap-1 px-1 pb-1"
        >
          <p id={id} role="status" className="min-w-0 grow basis-48 break-words text-xs">
            {candidate && name
              ? t('reviewModel', { current: name, next: candidate.display_name })
              : t('chooseReplacement')}
          </p>
          <div className="ml-auto flex max-w-full flex-wrap items-center justify-end gap-1">
            {candidate && (
              <Button
                type="button"
                className="min-h-11"
                variant="ghost"
                disabled={pending}
                aria-label={t('cancelModel')}
                onClick={() => {
                  choose(null)
                  setError(null)
                  trigger.current?.focus()
                }}
              >
                {copy('cancel')}
              </Button>
            )}
            <Button
              type="button"
              className="min-h-11"
              disabled={!next || pending || disabled}
              onClick={() => void apply()}
            >
              {t('applyModel')}
            </Button>
          </div>
          {error && (
            <p role="alert" className="basis-full text-body">
              {t(error)}
            </p>
          )}
        </div>
      )}
    </>
  )
}
