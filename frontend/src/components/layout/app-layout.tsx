'use client'

import { useEffect, type ReactNode } from 'react'
import { usePathname } from 'next/navigation'
import { useTranslations } from 'next-intl'
import { SidebarProvider, SidebarInset } from '@/components/ui/sidebar'
import { TooltipProvider } from '@/components/ui/tooltip'
import { QueryProvider } from '@/lib/providers/query-provider'
import { OrgContextProvider } from '@/lib/providers/org-context-provider'
import { useSession } from '@/lib/auth/session'
import { takeOfficeReturn } from '@/lib/auth/office-return'
import { isPublicAuthPage } from '@/lib/auth/public-pages'
import { ApprovalAttention } from './approval-attention'
import { OAuthOutcomeListener } from './oauth-outcome-listener'
import { AppSidebar } from '@/components/layout/app-sidebar'
import { SettingsSidebar } from '@/components/layout/settings-sidebar'
import { AppHeader } from '@/components/layout/app-header'
import { OnboardingDialog } from '@/components/auth/OnboardingDialog'
import { AssistantSideChatProvider } from '@/components/agent/assistant-side-chat-provider'

const BARE_ROUTE_PREFIXES = ['/shared/', '/invite/'] as const

function OfficeLoginReturn() {
  const { data: user } = useSession()
  useEffect(() => {
    if (!user) return
    const target = takeOfficeReturn()
    if (target) window.location.replace(target)
  }, [user])
  return null
}

export function AppLayout({
  children,
  initialSidebarWidth,
}: {
  children: ReactNode
  initialSidebarWidth?: number | null
}) {
  const pathname = usePathname()
  const t = useTranslations('common.a11y')
  const isBare =
    (pathname ? isPublicAuthPage(pathname) : false) ||
    BARE_ROUTE_PREFIXES.some((prefix) => pathname?.startsWith(prefix))
  const isSettingsRoute = pathname === '/settings' || pathname?.startsWith('/settings/')

  return (
    <QueryProvider>
      {pathname === '/' && <OfficeLoginReturn />}
      <TooltipProvider>
        {isBare ? (
          children
        ) : (
          <OrgContextProvider>
            <OAuthOutcomeListener />
            <ApprovalAttention>
              <SidebarProvider
                initialSidebarWidth={initialSidebarWidth}
                className="relative overflow-hidden"
              >
                <AssistantSideChatProvider>
                  <a href="#main-content" className="moldy-popover moldy-skip-link">
                    {t('skipToMain')}
                  </a>
                  {isSettingsRoute ? <SettingsSidebar /> : <AppSidebar />}
                  <SidebarInset id="main-content" tabIndex={-1}>
                    <AppHeader />
                    <div className="flex min-h-0 flex-1 flex-col overflow-hidden">{children}</div>
                    <OnboardingDialog />
                  </SidebarInset>
                </AssistantSideChatProvider>
              </SidebarProvider>
            </ApprovalAttention>
          </OrgContextProvider>
        )}
      </TooltipProvider>
    </QueryProvider>
  )
}
