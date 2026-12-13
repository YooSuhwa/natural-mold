'use client'

import { useEffect, useState, type FormEvent } from 'react'
import Link from 'next/link'
import { useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { readRecoveryEmail, rememberRecoveryEmail } from '@/lib/auth/entry-state'
import { useRequestPasswordReset } from '@/lib/hooks/useAuth'

export function ForgotPasswordForm() {
  const t = useTranslations('auth.recovery')
  const requestReset = useRequestPasswordReset()
  const [email, setEmail] = useState('')
  const [state, setState] = useState<'idle' | 'working' | 'sent' | 'error'>('idle')

  useEffect(() => {
    const previous = readRecoveryEmail()
    if (previous) queueMicrotask(() => setEmail((current) => current || previous))
  }, [])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setState('working')
    try {
      await requestReset.mutateAsync(email)
      rememberRecoveryEmail('')
      setState('sent')
    } catch {
      setState('error')
    } finally {
      requestReset.reset()
    }
  }

  return (
    <div className="grid gap-4">
      <h1 className="moldy-auth-title">{t('title')}</h1>
      {state === 'sent' ? (
        <p role="status" className="text-sm">
          {t('sent')}
        </p>
      ) : (
        <form
          onSubmit={(event) => void submit(event)}
          aria-busy={state === 'working'}
          className="grid gap-3"
        >
          <label htmlFor="recovery-email" className="text-sm font-medium">
            {t('email')}
          </label>
          <Input
            id="recovery-email"
            type="email"
            autoComplete="email"
            required
            value={email}
            onChange={(event) => setEmail(event.target.value)}
          />
          {state === 'error' ? (
            <p role="alert" className="text-sm text-destructive">
              {t('unavailable')}
            </p>
          ) : null}
          <Button type="submit" disabled={state === 'working'}>
            {t('send')}
          </Button>
        </form>
      )}
      <div className="flex flex-wrap items-center gap-4 text-sm">
        <Link
          href="/login"
          className="text-primary-strong-text hover:underline"
          onClick={() => rememberRecoveryEmail('')}
        >
          {t('login')}
        </Link>
        <a href="mailto:support@moldyai.com" className="text-primary-strong-text hover:underline">
          {t('support')}
        </a>
      </div>
      <p className="text-xs text-muted-foreground">{t('supportHint')}</p>
    </div>
  )
}
