'use client'

import { useEffect, useRef, useState, type FormEvent } from 'react'
import Link from 'next/link'
import { useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { ApiError } from '@/lib/api/client'
import { useConfirmPasswordReset } from '@/lib/hooks/useAuth'

export function ResetPasswordForm() {
  const t = useTranslations('auth.recovery')
  const confirmReset = useConfirmPasswordReset()
  const token = useRef('')
  const [password, setPassword] = useState('')
  const [visible, setVisible] = useState(false)
  const [state, setState] = useState<'loading' | 'idle' | 'working' | 'done' | 'invalid' | 'error'>(
    'loading',
  )

  useEffect(() => {
    const hash = window.location.hash.slice(1)
    if (hash && /^[A-Za-z0-9_-]{30,128}$/.test(hash)) token.current = hash
    if (hash) window.history.replaceState(window.history.state, '', window.location.pathname)
    setState(token.current ? 'idle' : 'invalid')
  }, [])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setState('working')
    try {
      await confirmReset.mutateAsync({ token: token.current, password })
      token.current = ''
      setPassword('')
      setState('done')
    } catch (error) {
      if (error instanceof ApiError && error.code === 'password_reset_invalid') {
        token.current = ''
        setPassword('')
        setState('invalid')
      } else {
        setState('error')
      }
    } finally {
      confirmReset.reset()
    }
  }

  return (
    <div className="grid gap-4">
      <h1 className="moldy-auth-title">{t('newTitle')}</h1>
      {state === 'invalid' ? (
        <>
          <p role="alert" className="text-sm">
            {t('invalid')}
          </p>
          <Link
            className="text-sm text-primary-strong-text hover:underline"
            href="/forgot-password"
          >
            {t('newLink')}
          </Link>
        </>
      ) : state === 'done' ? (
        <>
          <p role="status" className="text-sm">
            {t('done')}
          </p>
          <Link className="text-sm text-primary-strong-text hover:underline" href="/login">
            {t('newLogin')}
          </Link>
        </>
      ) : state === 'loading' ? (
        <p role="status" className="text-sm">
          {t('loading')}
        </p>
      ) : (
        <form
          onSubmit={(event) => void submit(event)}
          aria-busy={state === 'working'}
          className="grid gap-3"
        >
          <label htmlFor="reset-password" className="text-sm font-medium">
            {t('password')}
          </label>
          <div className="flex gap-2">
            <Input
              id="reset-password"
              type={visible ? 'text' : 'password'}
              autoComplete="new-password"
              aria-describedby="reset-password-hint"
              required
              minLength={8}
              maxLength={128}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
            <Button
              type="button"
              variant="outline"
              aria-pressed={visible}
              onClick={() => setVisible(!visible)}
            >
              {visible ? t('hide') : t('show')}
            </Button>
          </div>
          <p id="reset-password-hint" className="text-xs text-muted-foreground">
            {t('passwordHint')}
          </p>
          {state === 'error' ? (
            <p role="alert" className="text-sm text-destructive">
              {t('failed')}
            </p>
          ) : null}
          <Button type="submit" disabled={state === 'working'}>
            {t('save')}
          </Button>
        </form>
      )}
    </div>
  )
}
