'use client'

import { Suspense, useEffect, useState, type FormEvent } from 'react'
import { useSearchParams } from 'next/navigation'
import { useTranslations } from 'next-intl'

import { RegisterForm } from '@/components/auth/RegisterForm'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import type { SignupChallenge } from '@/lib/types/user'
import { restoreChallenge, storeChallenge } from '@/lib/auth/entry-state'
import { ApiError } from '@/lib/api/client'
import { useRegister } from '@/lib/hooks/useAuth'

function RegisterPageInner() {
  const { register, confirm, resend } = useRegister()
  const invitation = useSearchParams().get('invitation')
  const [challenge, setChallenge] = useState(restoreChallenge)
  const [email, setEmail] = useState('')

  if (!challenge) {
    return (
      <RegisterForm
        initialEmail={email}
        onSubmit={async (data) => {
          const result = await register.mutateAsync(
            invitation ? { ...data, invitation_token: invitation } : data,
          )
          register.reset()
          if ('challenge_id' in result) {
            const pending = { ...result, email: data.email }
            storeChallenge(pending)
            setChallenge(pending)
          }
        }}
        isLoading={register.isPending}
        error={register.error}
      />
    )
  }
  return (
    <SignupCodeForm
      challenge={challenge}
      email={challenge.email ?? ''}
      error={confirm.error ?? resend.error}
      busy={confirm.isPending || resend.isPending}
      onVerify={async (code) => {
        await confirm.mutateAsync({ challengeId: challenge.challenge_id, code })
        storeChallenge(null)
        confirm.reset()
      }}
      onResend={async () => {
        confirm.reset()
        const result = await resend.mutateAsync(challenge.challenge_id)
        const pending = { ...result, email: challenge.email }
        storeChallenge(pending)
        setChallenge(pending)
      }}
      onBack={() => {
        confirm.reset()
        resend.reset()
        storeChallenge(null)
        setEmail(challenge.email ?? '')
        setChallenge(null)
      }}
    />
  )
}

function SignupCodeForm({
  challenge,
  email,
  error,
  busy,
  onVerify,
  onResend,
  onBack,
}: {
  challenge: SignupChallenge
  email: string
  error: unknown
  busy: boolean
  onVerify: (code: string) => Promise<void>
  onResend: () => Promise<void>
  onBack: () => void
}) {
  const t = useTranslations('auth.signupCode')
  const [code, setCode] = useState('')
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [])
  const wait = Math.max(0, Math.ceil((Date.parse(challenge.resend_after) - now) / 1000))
  const expired = Date.parse(challenge.expires_at) <= now
  const expiredAttempt = error instanceof ApiError && error.code === 'signup_challenge_expired'
  const message = error instanceof ApiError ? error.message : error ? t('failed') : ''
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    void onVerify(code).catch(() => {})
  }
  return (
    <form onSubmit={submit} aria-busy={busy} className="grid gap-4">
      <h1 className="moldy-auth-title">{t('title')}</h1>
      <p className="text-sm text-muted-foreground">
        {email ? t('sentTo', { email }) : t('instruction')}
      </p>
      <div className="grid gap-2">
        <label htmlFor="signup-code" className="text-sm font-medium">
          {t('code')}
        </label>
        <Input
          autoFocus
          id="signup-code"
          type="text"
          inputMode="numeric"
          autoComplete="one-time-code"
          value={code}
          onChange={(event) => setCode(event.target.value.replace(/[^0-9]/g, '').slice(0, 6))}
          aria-invalid={!!message || undefined}
          aria-describedby={message || expired ? 'signup-code-error' : undefined}
          disabled={busy || expiredAttempt}
        />
        {message || expired ? (
          <p id="signup-code-error" role="alert" className="text-sm text-destructive">
            {message || t('expired')}
          </p>
        ) : null}
      </div>
      <Button type="submit" disabled={busy || code.length !== 6 || expired || expiredAttempt}>
        {t('confirm')}
      </Button>
      <div className="flex flex-wrap items-center gap-3">
        <Button
          type="button"
          variant="ghost"
          disabled={busy || wait > 0 || expiredAttempt}
          onClick={() => {
            setCode('')
            void onResend().catch(() => {})
          }}
        >
          {t('resend')}
        </Button>
        {wait > 0 ? (
          <span className="text-sm text-muted-foreground">{t('wait', { seconds: wait })}</span>
        ) : null}
        <Button type="button" variant="ghost" disabled={busy} onClick={onBack}>
          {expiredAttempt ? t('restart') : t('edit')}
        </Button>
      </div>
    </form>
  )
}

export default function RegisterPage() {
  return (
    <Suspense fallback={null}>
      <RegisterPageInner />
    </Suspense>
  )
}
