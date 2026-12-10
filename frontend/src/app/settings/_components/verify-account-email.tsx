'use client'

import { useState, type FormEvent } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { authApi } from '@/lib/api/auth'
import { ApiError } from '@/lib/api/client'
import { SESSION_QUERY_KEY } from '@/lib/auth/session'

export function VerifyAccountEmail({ verified, email }: { verified: boolean; email: string }) {
  const t = useTranslations('auth.verifyAccount')
  const query = useQueryClient()
  const [stage, setStage] = useState<'closed' | 'password' | 'code'>('closed')
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [confirmed, setConfirmed] = useState(false)

  if (verified || confirmed)
    return (
      <p role="status" className="mt-4 text-sm">
        {t('verified')}
      </p>
    )
  if (stage === 'closed') {
    return (
      <Button className="mt-4" variant="outline" onClick={() => setStage('password')}>
        {t('start')}
      </Button>
    )
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      if (stage === 'password') {
        await authApi.requestEmailVerification(input)
        setStage('code')
      } else {
        await authApi.confirmEmailVerification(input)
        setConfirmed(true)
        void query.invalidateQueries({ queryKey: SESSION_QUERY_KEY })
      }
      setInput('')
    } catch (failure) {
      setError(failure instanceof ApiError ? failure.message : t('failed'))
    } finally {
      setBusy(false)
    }
  }

  const isCode = stage === 'code'
  return (
    <form
      onSubmit={(event) => void submit(event)}
      aria-busy={busy}
      className="mt-4 grid gap-2 border-t pt-4"
    >
      {isCode ? <p className="text-sm">{t('sent', { email })}</p> : null}
      <label className="text-sm font-medium" htmlFor="account-email-verification">
        {isCode ? t('code') : t('password')}
      </label>
      <Input
        key={stage}
        id="account-email-verification"
        type={isCode ? 'text' : 'password'}
        inputMode={isCode ? 'numeric' : undefined}
        autoComplete={isCode ? 'one-time-code' : 'current-password'}
        value={input}
        onChange={(event) =>
          setInput(
            isCode ? event.target.value.replace(/[^0-9]/g, '').slice(0, 6) : event.target.value,
          )
        }
        maxLength={isCode ? 6 : 128}
        required
        aria-invalid={!!error || undefined}
        aria-describedby={error ? 'account-verification-error' : undefined}
      />
      {error ? (
        <p role="alert" id="account-verification-error" className="text-sm text-destructive">
          {error}
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" disabled={busy || (isCode && input.length !== 6)}>
          {isCode ? t('confirm') : t('send')}
        </Button>
        {isCode ? (
          <Button
            type="button"
            variant="ghost"
            disabled={busy}
            onClick={() => {
              setInput('')
              setError('')
              setStage('password')
            }}
          >
            {t('resend')}
          </Button>
        ) : null}
      </div>
    </form>
  )
}
