'use client'

import { notifyAccessChange } from '@moldy/room-client/access-change'
import { useConfirmDialog } from '@/components/shared/confirm-dialog'
import { useQueryClient } from '@tanstack/react-query'
import { createStore, Provider as JotaiProvider } from 'jotai'
import { useTranslations } from 'next-intl'
import { usePathname, useRouter } from 'next/navigation'
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { flushSync } from 'react-dom'

import { useSwitchActiveOrganization } from '@/lib/hooks/use-organizations'
import { beginOrgSwitch, finishOrgSwitch } from '@/lib/org-scope/org-scope-signal'
import { purgeOrgClientState } from '@/lib/org-scope/purge-org-client-state'
import { hasUnsavedOrgDrafts } from '@/lib/org-scope/unsaved-drafts'
import { organizationQueryKeys } from '@/lib/query-keys/organizations'
import type { OrganizationSummary } from '@/lib/types/organization'

export type OrgSwitchResult = 'switched' | 'cancelled'

interface OrgContextValue {
  readonly isSwitching: boolean
  readonly switchOrganization: (orgId: string) => Promise<OrgSwitchResult>
}

const OrgContext = createContext<OrgContextValue | null>(null)

export function useOrgContext(): OrgContextValue {
  const value = useContext(OrgContext)
  if (!value) throw new Error('useOrgContext must be used within OrgContextProvider')
  return value
}

const ROLE_INDEPENDENT_SETTINGS = new Set([
  '/settings/appearance',
  '/settings/security',
  '/settings/memory',
  '/settings/usage',
])

export function orgSwitchLandingPath(pathname: string | null): string {
  return pathname && ROLE_INDEPENDENT_SETTINGS.has(pathname) ? pathname : '/'
}

export const LANDING_TIMEOUT_MS = 5_000

type SwitchPhase =
  | { readonly kind: 'idle' }
  | { readonly kind: 'purging' }
  | { readonly kind: 'landing'; readonly path: string }

export function OrgContextProvider({ children }: { readonly children: ReactNode }) {
  const t = useTranslations('sidebar.orgSwitcher')
  const router = useRouter()
  const pathname = usePathname()
  const { ask, dialog } = useConfirmDialog(pathname)
  const queryClient = useQueryClient()
  const { mutateAsync, isPending } = useSwitchActiveOrganization()
  const [store, setStore] = useState(() => createStore())
  const [phase, setPhase] = useState<SwitchPhase>({ kind: 'idle' })
  const refetchOrgListAfterRemount = useRef(false)
  const isSwitching = isPending || phase.kind !== 'idle'

  const switchOrganization = useCallback(
    async (orgId: string): Promise<OrgSwitchResult> => {
      if (isSwitching) return 'cancelled'
      if (hasUnsavedOrgDrafts() && !(await ask(t('discardDraftsConfirm'), t('discardAndSwitch')))) {
        return 'cancelled'
      }
      const result = await mutateAsync(orgId)
      const landing = orgSwitchLandingPath(pathname)

      notifyAccessChange('organization')
      beginOrgSwitch()
      flushSync(() => setPhase({ kind: 'purging' }))
      await purgeOrgClientState(queryClient)
      queryClient.setQueryData<OrganizationSummary[]>(organizationQueryKeys.mine, (current) =>
        current?.map((org) => ({ ...org, is_active: org.id === result.org_id })),
      )
      router.replace(landing)
      setPhase({ kind: 'landing', path: landing })
      return 'switched'
    },
    [ask, isSwitching, mutateAsync, pathname, queryClient, router, t],
  )

  const landed = phase.kind === 'landing' && pathname === phase.path
  const pendingLanding = phase.kind === 'landing' && !landed ? phase.path : null
  useEffect(() => {
    if (pendingLanding === null) return
    const timer = setTimeout(() => window.location.assign(pendingLanding), LANDING_TIMEOUT_MS)
    return () => clearTimeout(timer)
  }, [pendingLanding])
  useEffect(() => {
    if (!landed) return
    finishOrgSwitch()
    /* eslint-disable react-hooks/set-state-in-effect -- remount once the route is safe */
    setStore(createStore())
    setPhase({ kind: 'idle' })
    /* eslint-enable react-hooks/set-state-in-effect */
    refetchOrgListAfterRemount.current = true
  }, [landed])

  useEffect(() => {
    if (!refetchOrgListAfterRemount.current) return
    refetchOrgListAfterRemount.current = false
    void queryClient.invalidateQueries({ queryKey: organizationQueryKeys.mine })
  }, [queryClient, store])

  const value = useMemo(
    () => ({ isSwitching, switchOrganization }),
    [isSwitching, switchOrganization],
  )

  return (
    <OrgContext.Provider value={value}>
      {dialog}
      {phase.kind === 'idle' ? (
        <JotaiProvider store={store}>{children}</JotaiProvider>
      ) : (
        <div
          role="status"
          aria-live="polite"
          data-testid="org-switching"
          className="flex h-svh w-full items-center justify-center text-sm text-muted-foreground"
        >
          {t('switching')}
        </div>
      )}
    </OrgContext.Provider>
  )
}
