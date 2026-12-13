'use client'
import { useQueryClient } from '@tanstack/react-query'
import { usePathname } from 'next/navigation'
import { useTranslations } from 'next-intl'
import { CompletedChats, useCompletedChats } from '@/lib/chat/completions'
import { useUnreadChats } from '@/lib/hooks/use-conversations'
import { useEffect, useRef, type ReactNode } from 'react'

import { approvalNotices, listenApprovals } from '@/lib/approval-attention'
import { useSession } from '@/lib/auth/session'
import { usePendingApprovalCount, usePendingClocks } from '@/lib/hooks/use-approvals'
import { useActiveOrganization } from '@/lib/hooks/use-organizations'
import { useOrgContext } from '@/lib/providers/org-context-provider'
import { approvalQueryKeys } from '@/lib/query-keys/approvals'

export function ApprovalAttention({ children }: { children: ReactNode }) {
  const { data: user } = useSession()
  const { activeOrganization: org, isError } = useActiveOrganization()
  const { isSwitching } = useOrgContext()
  const active = user && org && !isError && !isSwitching
  const unread = useUnreadChats(active ? org.id : undefined, active ? user.id : undefined)
  return (
    <CompletedChats value={active && unread.isSuccess ? unread.data : []}>
      {active && <PendingAttention key={JSON.stringify([user.id, org.id])} />}
      {children}
    </CompletedChats>
  )
}

function PendingAttention() {
  const t = useTranslations('chat.approval')
  const client = useQueryClient()
  const path = usePathname()
  const pending = usePendingApprovalCount()
  const count = pending.isSuccess && pending.isFetchedAfterMount ? pending.data.count : 0
  const completed = useCompletedChats()
  const titleCount =
    count || (pending.isSuccess && pending.isFetchedAfterMount ? completed.length : 0)
  const clocks = usePendingClocks(count > 0)
  const target = useRef<HTMLSpanElement>(null)
  const previous = useRef<typeof clocks>(undefined)
  const seen = useRef(new Map<string, number>())
  useEffect(() => {
    if (!titleCount) return
    const original = document.title
    const title = `(${titleCount}) ${original}`
    document.title = title
    return () => {
      if (document.title === title) document.title = original
    }
  }, [titleCount, path])
  useEffect(() => {
    const refresh = () => {
      void client.invalidateQueries({ queryKey: approvalQueryKeys.all })
    }
    const stop = listenApprovals((reason, peer) => {
      if (peer || reason === 'arrival') refresh()
      else {
        void client.invalidateQueries({ queryKey: approvalQueryKeys.pendingCount })
        void client.invalidateQueries({ queryKey: approvalQueryKeys.clocks })
      }
    })
    const onShow = () => {
      if (!document.hidden)
        void client.invalidateQueries({ queryKey: approvalQueryKeys.pendingCount })
    }
    document.addEventListener('visibilitychange', onShow)
    return () => {
      stop()
      document.removeEventListener('visibilitychange', onShow)
    }
  }, [client])
  useEffect(() => {
    const node = target.current
    if (!node) return
    if (!count) {
      previous.current = undefined
      node.textContent = ''
      return
    }
    if (!clocks) return
    const pendingIds = new Set(clocks.map((clock) => clock.id))
    if (previous.current?.some((clock) => !pendingIds.has(clock.id))) node.textContent = ''
    previous.current = clocks
    if (!clocks.length) return
    const tick = () => {
      if (document.hidden) return
      const notices = approvalNotices(seen.current, clocks, Date.now())
      if (notices.length)
        node.replaceChildren(
          document.createTextNode(notices.map((n) => t(`notice.${n}`)).join(' ')),
        )
      if (notices.includes('elapsed'))
        void client.invalidateQueries({ queryKey: approvalQueryKeys.all })
    }
    tick()
    const timer = setInterval(tick, 1000)
    return () => clearInterval(timer)
  }, [client, count, clocks, t])
  return <span ref={target} role="status" aria-atomic="true" className="sr-only" />
}
