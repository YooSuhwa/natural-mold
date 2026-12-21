'use client'

import { useEffect, useId, useRef, useState } from 'react'
import {
  CheckIcon,
  ChevronDownIcon,
  LockKeyholeIcon,
  ShieldCheckIcon,
  ShieldIcon,
} from 'lucide-react'
import { useLocale, useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { DialogShell } from '@/components/shared/dialog-shell'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { actions, type MainAccess, type Mode, type Preview } from './main-access'

const icons = { read_only: LockKeyholeIcon, standard: ShieldIcon, full: ShieldCheckIcon }
function explanation(reason?: string | null) {
  switch (reason) {
    case 'first':
    case 'standard_required':
    case 'model':
    case 'login':
    case 'policy':
    case 'busy':
      return reason
    default:
      return 'unavailable'
  }
}

function useClockTime() {
  const locale = useLocale()
  return (value: string) =>
    new Date(value).toLocaleTimeString(locale, {
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    })
}

export function AccessNotice({ access }: { access: MainAccess }) {
  const t = useTranslations('moldyHome.access')
  const time = useClockTime()
  const [waiting, setWaiting] = useState(false)
  useEffect(() => {
    if (!access.changing) return
    const timer = window.setTimeout(() => setWaiting(true), 250)
    return () => {
      window.clearTimeout(timer)
      setWaiting(false)
    }
  }, [access.changing])
  const reason = access.view?.reason
  const deadline = access.mode === 'full' && access.view?.expires_at
  const ending = access.expiry
    ? 'soon'
    : reason === 'revoked' || reason === 'expired'
      ? reason
      : null
  const feedback = access.notice === 'saved' ? null : access.notice
  const text = access.failedCheck
    ? access.expiry?.expired
      ? 'expired'
      : 'error'
    : waiting && access.changing
      ? 'checking'
      : (feedback ?? ending ?? access.notice)
  if (!text) return null
  const message =
    deadline && (text === 'soon' || text === 'saved')
      ? t(text === 'soon' ? 'soon' : 'granted', { time: time(deadline) })
      : t(text)
  return (
    <div
      role="status"
      aria-live="polite"
      data-main-access-notice
      className="flex w-full min-w-0 flex-wrap items-center gap-1 px-2 text-xs text-muted-foreground"
    >
      <span>{message}</span>
      {access.failedCheck || text === 'error' ? (
        <Button
          type="button"
          variant="ghost"
          className="min-h-11"
          onClick={() => {
            access.clear()
            void access.refresh()
          }}
        >
          {t('retry')}
        </Button>
      ) : (
        access.notice === text && (
          <Button variant="ghost" className="min-h-11" type="button" onClick={access.clear}>
            {t('close')}
          </Button>
        )
      )}
    </div>
  )
}
type Prompt =
  | { mode: 'standard'; revision: string }
  | { mode: 'full'; revision: string; preview: Preview }

export function AccessChoice({
  access,
  organization,
  user,
  disabled,
}: {
  access: MainAccess
  organization: string
  user: string
  disabled: boolean
}) {
  const t = useTranslations('moldyHome.access')
  const time = useClockTime()
  const trigger = useRef<HTMLButtonElement>(null)
  const [prompt, setPrompt] = useState<Prompt>()
  const [accepted, setAccepted] = useState(false)
  const [expired, setExpired] = useState(false)
  const preview = prompt?.mode === 'full' ? prompt.preview : undefined
  const id = useId()
  const { view, mode, failedCheck } = access
  useEffect(() => {
    if (!preview) return
    const handle = window.setTimeout(
      () => setExpired(true),
      Math.max(0, Date.parse(preview.preview_expires_at) - Date.now()),
    )
    return () => window.clearTimeout(handle)
  }, [preview])
  if (!access.supported)
    return <span className="text-xs text-muted-foreground">{t('unsupported')}</span>
  if (!view || !mode) return null
  const Icon = icons[mode]
  const until =
    view.expires_at && mode === 'full' ? t('expires', { time: time(view.expires_at) }) : undefined
  const allowed = view.eligible_actions.includes(actions[0]) && view.options.full.enabled
  const why =
    view.reason === 'policy_error'
      ? 'error'
      : mode === 'read_only'
        ? 'standard_required'
        : explanation(view.options.full.reason)
  const busy = access.pending || access.modelSaving
  const changed =
    prompt &&
    (prompt.revision !== view.revision ||
      (prompt.mode === 'full' && (!allowed || mode !== 'standard')))
  async function choose(next: Mode) {
    if (!view || next === mode || busy) return
    setAccepted(false)
    setExpired(false)
    if (next === 'standard' && mode === 'read_only') {
      setPrompt({ mode: 'standard', revision: view.revision })
      return
    }
    const record = await access.update(next)
    if (record) setPrompt({ mode: 'full', revision: record.revision, preview: record })
  }
  return (
    <>
      <DropdownMenu
        onOpenChange={(open, details) => {
          if (open && busy) details.cancel()
        }}
      >
        <DropdownMenuTrigger
          ref={trigger}
          render={(props, { open }) => (
            <Button
              {...props}
              type="button"
              variant="ghost"
              aria-expanded={open}
              className="min-h-11 min-w-0 gap-1 px-2 text-sm aria-disabled:opacity-50"
            />
          )}
          aria-disabled={busy || undefined}
          onMouseDown={(event) => {
            if (busy) event.preventBaseUIHandler()
          }}
          aria-describedby={id}
          aria-label={t('name') + ' · ' + t(mode)}
        >
          <Icon aria-hidden />
          <span>{failedCheck && mode === 'full' ? t('checking') : t(mode)}</span>
          <ChevronDownIcon aria-hidden />
        </DropdownMenuTrigger>
        <span id={id} className="sr-only">
          {t(`${mode}Help`)} {until || (!allowed && t(why))}
        </span>
        <DropdownMenuContent side="top" className="w-72 max-w-full p-1 data-closed:hidden">
          {(['read_only', 'standard', 'full'] as const).map((next) => {
            const ItemIcon = icons[next]
            const raising = next === 'full' || (next === 'standard' && mode === 'read_only')
            const unavailable = next === 'full' && !allowed
            return (
              <DropdownMenuItem
                key={next}
                disabled={
                  next === mode ||
                  !view.options[next].enabled ||
                  unavailable ||
                  (raising && (access.blocked || disabled))
                }
                onClick={() => void choose(next)}
                className="min-h-11 items-start gap-2 whitespace-normal p-2"
              >
                <ItemIcon aria-hidden className="mt-0.5" />
                <span className="min-w-0 flex-1">
                  <span className="block font-medium">{t(next)}</span>
                  <span className="block text-xs leading-relaxed text-muted-foreground">
                    {t(`${next}Help`)}
                  </span>
                  {next === 'full' && (until || unavailable) && (
                    <span className="mt-1 block text-xs">{until || t(why)}</span>
                  )}
                </span>
                {next === mode && <CheckIcon aria-hidden />}
              </DropdownMenuItem>
            )
          })}
        </DropdownMenuContent>
      </DropdownMenu>
      <DialogShell
        open={!!prompt}
        height="compact"
        finalFocus={trigger}
        className="max-h-dvh overflow-y-auto"
        onOpenChange={(open) => {
          if (!open) setPrompt(undefined)
        }}
      >
        {prompt && (
          <>
            <DialogShell.Header
              title={t(preview ? 'review' : 'toStandard')}
              description={
                <span className="wrap-anywhere">{t('scope', { organization, user })}</span>
              }
              className="shrink-0"
            />
            <DialogShell.Body className="shrink-0 flex-none space-y-3">
              {preview ? (
                <div className="grid gap-3">
                  <label className="moldy-muted-panel flex min-h-11 items-center gap-3 p-3 font-medium">
                    <Checkbox
                      checked={accepted}
                      onCheckedChange={setAccepted}
                      disabled={expired || !!changed || failedCheck}
                    />
                    {t('draft')}
                  </label>
                  <p className="text-sm leading-relaxed">{t('draftHelp')}</p>
                  <div>
                    <p className="font-medium">
                      {t('duration', { time: time(preview.expires_at) })}
                    </p>
                    <p className="mt-1 text-xs text-muted-foreground">
                      {t('deadline', { time: time(preview.preview_expires_at) })}
                    </p>
                  </div>
                </div>
              ) : (
                <p>{t('standardDetail')}</p>
              )}
              {(expired || changed || failedCheck) && (
                <p role="alert">{t(expired ? 'expired' : changed ? 'changed' : 'error')}</p>
              )}
            </DialogShell.Body>
            <DialogShell.Footer className="flex-wrap px-4">
              <Button
                type="button"
                className="min-h-11"
                variant="outline"
                onClick={() => setPrompt(undefined)}
              >
                {t('cancel')}
              </Button>
              <Button
                type="button"
                className="min-h-11"
                disabled={
                  !!changed || expired || access.blocked || disabled || (!!preview && !accepted)
                }
                onClick={() => {
                  setPrompt(undefined)
                  void access.update(prompt.mode, preview)
                }}
              >
                {t(preview ? 'confirm' : 'switch')}
              </Button>
            </DialogShell.Footer>
          </>
        )}
      </DialogShell>
    </>
  )
}
