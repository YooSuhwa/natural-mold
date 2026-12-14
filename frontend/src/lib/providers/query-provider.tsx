'use client'

import { guardAccessChanges } from '@moldy/room-client/access-change'
import { clearOrgScopedStorage } from '@/lib/org-scope/org-scoped-storage'
import { resetOrgScopedModuleState } from '@/lib/org-scope/org-scope-reset'
import { rememberOfficeReturn } from '@/lib/auth/office-return'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useEffect, useState, type ReactNode } from 'react'
import { useTranslations } from 'next-intl'

import { setSessionExpiredHandler } from '@/lib/api/client'
import { isPublicAuthPage } from '@/lib/auth/public-pages'
import { showSessionExpiredToast } from '@/components/auth/session-expired-toast'

export function QueryProvider({ children }: { children: ReactNode }) {
  const t = useTranslations('auth.errors')

  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            staleTime: 30 * 1000,
            retry: 1,
          },
        },
      }),
  )

  useEffect(
    () =>
      guardAccessChanges(() => {
        queryClient.clear()
        rememberOfficeReturn(null)
        clearOrgScopedStorage()
        resetOrgScopedModuleState()
      }),
    [queryClient],
  )

  useEffect(() => {
    const handler = () => {
      try {
        queryClient.clear()
        clearOrgScopedStorage()
      } catch {}
      showSessionExpiredToast({
        title: t('sessionExpired'),
        description: t('sessionExpiredDesc'),
      })
      if (typeof window !== 'undefined') {
        const { pathname, search } = window.location
        if (!isPublicAuthPage(pathname)) {
          const callback = encodeURIComponent(pathname + search)
          window.location.href = `/login?callbackUrl=${callback}`
        }
      }
    }
    setSessionExpiredHandler(handler)
    return () => setSessionExpiredHandler(null)
  }, [queryClient, t])

  return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
}
