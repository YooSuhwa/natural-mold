'use client'

import { useQuery } from '@tanstack/react-query'
import { CheckCircle2Icon, SparklesIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import Image from 'next/image'
import Link from 'next/link'
import { usePathname, useRouter, useSearchParams } from 'next/navigation'
import { Suspense, useEffect, useState, type ReactNode } from 'react'

import { OfficeSproutFrame } from '@/components/auth/OfficeSproutFrame'
import { SESSION_QUERY_KEY } from '@/lib/auth/session'
import {
  finishOfficeLogin,
  officeReturnPath,
  rememberOfficeReturn,
  takeOfficeReturn,
} from '@/lib/auth/office-return'
import { getAuthPageSession } from '@/lib/auth/auth-page-session'
import type { User } from '@/lib/types/user'

const AUTH_STAR_COUNT = 5

export default function AuthLayout({ children }: { children: ReactNode }) {
  return (
    <Suspense fallback={null}>
      <AuthShell>{children}</AuthShell>
    </Suspense>
  )
}

function AuthShell({ children }: { children: ReactNode }) {
  const params = useSearchParams()
  const officeReturn = officeReturnPath(params.get('callbackUrl'))
  const authTabQuery = officeReturn ? '?' + new URLSearchParams({ callbackUrl: officeReturn }) : ''
  const pathname = usePathname()
  const router = useRouter()
  const t = useTranslations()
  const isLogin = pathname === '/login'
  const [submitted, setSubmitted] = useState(false)
  const isRecovery = pathname === '/forgot-password' || pathname === '/reset-password'
  const features = [
    t('auth.hero.features.noCode'),
    t('auth.hero.features.branching'),
    t('auth.hero.features.security'),
  ]

  const { data: user } = useQuery<User | null>({
    queryKey: SESSION_QUERY_KEY,
    queryFn: getAuthPageSession,
    staleTime: 5 * 60 * 1000,
    retry: false,
  })

  useEffect(() => {
    if (user && !isRecovery && !finishOfficeLogin()) router.replace('/')
  }, [user, isRecovery, router])

  useEffect(() => {
    if (params.get('sso_link') === 'pending') return
    if (params.has('sso_error')) {
      const retry = takeOfficeReturn()
      if (retry && !officeReturn) {
        const query = new URLSearchParams(params.toString())
        query.set('callbackUrl', retry)
        router.replace(pathname + '?' + query)
      }
    } else {
      rememberOfficeReturn(null)
    }
    const cancel = (event: PageTransitionEvent) => {
      if (event.persisted) rememberOfficeReturn(null)
    }
    window.addEventListener('pageshow', cancel)
    return () => window.removeEventListener('pageshow', cancel)
  }, [params, pathname, officeReturn, router])

  const leavingLogin = isLogin && submitted && Boolean(user)
  if (user && !isRecovery && !leavingLogin) return null

  return (
    <div className="auth-shell" data-login={isLogin || undefined}>
      {Array.from({ length: AUTH_STAR_COUNT }).map((_, i) => (
        <SparklesIcon
          key={`star-${i}`}
          aria-hidden
          className={`auth-star auth-star-${i + 1}`}
          strokeWidth={2.2}
        />
      ))}

      <header className="auth-topbar">
        <div className="auth-brand">
          <Image
            src="/logo.webp"
            unoptimized
            alt=""
            width={30}
            height={30}
            className="auth-brand-logo size-8 shrink-0 object-contain"
            priority
          />
          <span className="auth-brand-text">{t('auth.hero.brand')}</span>
        </div>
      </header>

      <main className="auth-main">
        <div className="auth-hero hidden lg:flex">
          <span className="auth-category">
            <span className="auth-category-dot" />
            {t('auth.hero.category')}
          </span>

          <h2 className="auth-heading auth-hero-title">
            {isLogin ? (
              <>
                {t('auth.hero.loginTitleLine1')}
                <br />
                {t('auth.hero.loginTitleLine2')}
              </>
            ) : (
              <>
                {t('auth.hero.registerTitleLine1')}
                <br />
                {t('auth.hero.registerTitleLine2')}
              </>
            )}
          </h2>

          <p className="auth-hero-copy">
            {isLogin ? t('auth.hero.loginSubtitle') : t('auth.hero.registerSubtitle')}
          </p>

          <div className="auth-feature-list">
            {features.map((text) => (
              <div key={text} className="auth-feature">
                <CheckCircle2Icon className="size-4 shrink-0 text-primary-strong-text" />
                {text}
              </div>
            ))}
          </div>
        </div>

        <div className="auth-card-column">
          <CardFrame login={isLogin} officeLogin={Boolean(officeReturn)} signedIn={leavingLogin}>
            <div
              className="auth-card"
              inert={leavingLogin}
              onSubmitCapture={isLogin ? () => setSubmitted(true) : undefined}
            >
              {!isRecovery ? (
                <nav
                  data-tab={isLogin ? 'login' : 'register'}
                  aria-label={t('auth.hero.navigation')}
                  className="auth-tabs"
                >
                  <span className="auth-tab-indicator" aria-hidden />
                  <Link
                    href={'/login' + authTabQuery}
                    aria-current={isLogin ? 'page' : undefined}
                    data-active={isLogin}
                    className="auth-tab focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    {t('auth.login.submit')}
                  </Link>
                  <Link
                    href={'/register' + authTabQuery}
                    aria-current={!isLogin ? 'page' : undefined}
                    data-active={!isLogin}
                    className="auth-tab focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    {t('auth.register.submit')}
                  </Link>
                </nav>
              ) : null}

              {children}
            </div>
          </CardFrame>
        </div>
      </main>

      <footer className="auth-footer">{t('auth.hero.copyright')}</footer>
    </div>
  )
}

function CardFrame({
  login,
  officeLogin,
  signedIn,
  children,
}: {
  login: boolean
  officeLogin: boolean
  signedIn: boolean
  children: ReactNode
}) {
  if (login)
    return (
      <OfficeSproutFrame officeLogin={officeLogin} signedIn={signedIn}>
        {children}
      </OfficeSproutFrame>
    )
  return (
    <div className="auth-card-wrap">
      <div aria-hidden className="auth-mascot">
        <div className="auth-mascot-halo" />
        <Image
          src="/moldy-mascot.webp"
          alt=""
          width={170}
          height={170}
          className="auth-mascot-image"
          draggable={false}
          priority
        />
      </div>
      {children}
    </div>
  )
}
