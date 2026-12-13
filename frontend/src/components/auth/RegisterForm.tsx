'use client'

import { EyeIcon, EyeOffIcon, Loader2Icon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { useState, type FormEvent } from 'react'

import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'

import { mapAuthError } from './auth-errors'
import { AuthAlert } from './AuthAlert'
import { PasswordStrengthMeter } from './PasswordStrengthMeter'

interface Props {
  onSubmit: (data: { email: string; password: string; display_name: string }) => Promise<void>
  isLoading: boolean
  error: unknown
  initialEmail?: string
}

export function RegisterForm({ onSubmit, isLoading, error, initialEmail }: Props) {
  const t = useTranslations()
  const [displayName, setDisplayName] = useState('')
  const [email, setEmail] = useState(initialEmail ?? '')
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [agreed, setAgreed] = useState(false)
  const [touched, setTouched] = useState<Record<string, boolean>>({})

  const nameError = touched.display_name && displayName.trim().length === 0
  const emailError = touched.email && !email.includes('@')
  const passwordTooShort = touched.password && password.length < 8
  const agreedError = touched.agreed && !agreed

  const formInvalid =
    displayName.trim().length === 0 || !email.includes('@') || password.length < 8 || !agreed

  const mapped = error ? mapAuthError(error, 'register') : null

  function handleSubmit(e: FormEvent) {
    e.preventDefault()
    setTouched({ display_name: true, email: true, password: true, agreed: true })
    if (formInvalid) {
      const id = !displayName.trim()
        ? 'reg-display-name'
        : !email.includes('@')
          ? 'reg-email'
          : password.length < 8
            ? 'reg-password'
            : 'reg-terms'
      document.getElementById(id)?.focus()
      return
    }
    void onSubmit({ display_name: displayName.trim(), email, password }).catch(() => {})
  }

  return (
    <form onSubmit={handleSubmit} aria-busy={isLoading} noValidate>
      <header className="mb-5">
        <h1 className="mb-1.5 moldy-auth-title">{t('auth.register.formTitle')}</h1>
      </header>

      {mapped && mapped.field === null ? (
        <div className="mb-3.5">
          <AuthAlert>{t(mapped.messageKey)}</AuthAlert>
        </div>
      ) : null}

      <fieldset disabled={isLoading} className="contents">
        <div className="grid gap-3.5">
          <div>
            <label htmlFor="reg-display-name" className="mb-1.5 block text-sm font-medium">
              {t('auth.register.name')}
            </label>
            <Input
              id="reg-display-name"
              type="text"
              autoComplete="nickname"
              required
              maxLength={80}
              placeholder={t('auth.register.namePlaceholder')}
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              onBlur={() => setTouched((p) => ({ ...p, display_name: true }))}
              aria-invalid={
                nameError ||
                mapped?.field === 'display_name' ||
                mapped?.field === 'name' ||
                undefined
              }
            />
            <p className="mt-1.5 text-xs text-muted-foreground">{t('auth.register.nameHelp')}</p>
            {nameError ? (
              <p className="mt-1.5 text-xs text-destructive">{t('auth.errors.nameRequired')}</p>
            ) : null}
          </div>

          <div>
            <label htmlFor="reg-email" className="mb-1.5 block text-sm font-medium">
              {t('auth.register.email')}
            </label>
            <Input
              id="reg-email"
              type="email"
              autoComplete="email"
              inputMode="email"
              required
              placeholder={t('auth.register.emailPlaceholder')}
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              onBlur={() => setTouched((p) => ({ ...p, email: true }))}
              aria-invalid={emailError || mapped?.field === 'email' || undefined}
              aria-describedby={mapped?.field === 'email' ? 'reg-email-error' : undefined}
            />
            {emailError ? (
              <p className="mt-1.5 text-xs text-destructive">{t('auth.errors.invalidEmail')}</p>
            ) : mapped?.field === 'email' ? (
              <p id="reg-email-error" className="mt-1.5 text-xs text-destructive">
                {t(mapped.messageKey)}
              </p>
            ) : null}
          </div>

          <div>
            <label htmlFor="reg-password" className="mb-1.5 block text-sm font-medium">
              {t('auth.register.password')}
            </label>
            <div className="relative">
              <Input
                id="reg-password"
                type={showPassword ? 'text' : 'password'}
                autoComplete="new-password"
                required
                value={password}
                maxLength={128}
                onChange={(e) => setPassword(e.target.value)}
                onBlur={() => setTouched((p) => ({ ...p, password: true }))}
                aria-invalid={passwordTooShort || mapped?.field === 'password' || undefined}
                aria-describedby={
                  password.length < 8 || mapped?.field === 'password'
                    ? 'reg-password-help'
                    : undefined
                }
                className="pr-12"
              />
              <button
                type="button"
                aria-pressed={showPassword}
                aria-label={showPassword ? t('auth.password.hide') : t('auth.password.show')}
                onClick={() => setShowPassword((v) => !v)}
                className="absolute inset-y-0 right-0 flex w-11 items-center justify-center text-muted-foreground hover:text-foreground focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring rounded"
              >
                {showPassword ? <EyeOffIcon className="size-4" /> : <EyeIcon className="size-4" />}
              </button>
            </div>
            {passwordTooShort || mapped?.field === 'password' ? (
              <p id="reg-password-help" className="mt-1.5 text-xs text-destructive">
                {t(
                  mapped?.field === 'password'
                    ? mapped.messageKey
                    : 'auth.register.strength.tooShort',
                )}
              </p>
            ) : password.length < 8 ? (
              <p id="reg-password-help" className="mt-1.5 text-xs text-muted-foreground">
                {t('auth.register.strength.hint')}
              </p>
            ) : (
              <PasswordStrengthMeter password={password} />
            )}
          </div>

          <div>
            <label className="flex items-start gap-2.5 text-sm cursor-pointer">
              <Checkbox
                id="reg-terms"
                checked={agreed}
                onCheckedChange={(v) => setAgreed(Boolean(v))}
                className="mt-0.5 shrink-0"
                aria-invalid={agreedError || undefined}
              />
              <span className="text-muted-foreground leading-relaxed">
                {t('auth.register.terms')}
              </span>
            </label>
            {agreedError ? (
              <p className="mt-1.5 pl-7 text-xs text-destructive">
                {t('auth.register.termsRequired')}
              </p>
            ) : null}
          </div>

          <Button type="submit" className="mt-0.5 w-full gap-2" disabled={isLoading}>
            {isLoading ? (
              <>
                <Loader2Icon className="size-4 animate-spin" aria-hidden />
                {t('auth.register.submitting')}
              </>
            ) : (
              t('auth.signupCode.request')
            )}
          </Button>
        </div>
      </fieldset>
    </form>
  )
}
