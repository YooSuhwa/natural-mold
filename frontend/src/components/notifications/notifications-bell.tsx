'use client'

import { useCompletedChats } from '@/lib/chat/completions'
import { BellIcon, CheckCheckIcon } from 'lucide-react'
import { useFormatter, useTranslations } from 'next-intl'
import { useRouter } from 'next/navigation'
import { useState } from 'react'
import { toast } from 'sonner'

import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { useActiveOrganization } from '@/lib/hooks/use-organizations'
import {
  useMarkAllNotificationsRead,
  useMarkNotificationRead,
  useNotifications,
  useOpenWorkNotification,
  useUnreadNotificationCount,
} from '@/lib/hooks/use-notifications'
import type { NotificationView } from '@/lib/types/notification'
import { cn } from '@/lib/utils'
import {
  isRoomApprovalNotification,
  isRoomEventNotification,
  isWorkNotification,
  notificationText,
} from './notification-text'

function badgeLabel(count: number): string {
  return count > 99 ? '99+' : String(count)
}

export function NotificationsBell() {
  const t = useTranslations('notifications')
  const format = useFormatter()
  const router = useRouter()
  const [open, setOpen] = useState(false)
  const orgId = useActiveOrganization().activeOrganization?.id
  const completed = useCompletedChats()
  const serverUnread = useUnreadNotificationCount(orgId).data?.total ?? 0
  const unread = serverUnread + completed.length
  const list = useNotifications(orgId, open)
  const openWork = useOpenWorkNotification()
  const markRead = useMarkNotificationRead(orgId)
  const markAll = useMarkAllNotificationsRead(orgId)
  const label = unread > 0 ? t('bellUnread', { count: unread }) : t('bell')
  const items = list.data?.items ?? []
  const checkingAccess =
    list.fetchStatus !== 'idle' &&
    items.some(
      (item) =>
        isRoomApprovalNotification(item) ||
        (item.payload.source !== 'room' && item.kind.startsWith('approval.')) ||
        isRoomEventNotification(item) ||
        isWorkNotification(item.kind),
    )

  function select(item: NotificationView) {
    setOpen(false)
    if (isRoomEventNotification(item)) {
      if (item.target?.accessible && item.link) {
        const url = new URL(item.link, window.location.origin)
        if (
          url.origin === window.location.origin &&
          /^\/projects\/[0-9a-f-]{36}$/.test(url.pathname) &&
          url.searchParams.get('notice') === item.id
        ) {
          router.push(url.pathname + url.search)
        }
      }
      return
    }
    if (isRoomApprovalNotification(item)) {
      if (
        item.target?.accessible &&
        item.link &&
        /^\/projects\/[\w-]+\?assignment=[\w-]+$/.test(item.link)
      ) {
        router.push(item.link)
      }
      return
    }
    if (!item.read_at) markRead.mutate(item.id)
    if (item.kind.startsWith('approval.') && !item.target?.accessible) return
    if (!isWorkNotification(item.kind)) {
      if (item.link) router.push(item.link)
      return
    }
    if (!item.target?.accessible) return
    openWork.mutate(
      { id: item.id, kind: item.kind, fallbackFilename: t('resultFilename') },
      {
        onSuccess: (path) => {
          if (path) router.push(path)
        },
        onError: () => toast.error(t('workUnavailable')),
      },
    )
  }

  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <DropdownMenuTrigger
        render={<button type="button" aria-label={label} />}
        className="moldy-sidebar-control relative inline-flex h-7 items-center justify-center rounded-lg px-1.5 data-open:bg-sidebar-accent"
        aria-label={label}
        title={label}
        data-testid="notifications-bell"
      >
        <BellIcon className="size-4" aria-hidden />
        {unread > 0 ? (
          <span
            aria-hidden
            className="absolute -top-1 -right-1 min-w-4 rounded-full bg-status-danger-bg px-1 text-xs leading-4 font-semibold text-status-danger-text"
          >
            {badgeLabel(unread)}
          </span>
        ) : null}
      </DropdownMenuTrigger>
      <DropdownMenuContent side="top" align="start" className="w-80">
        <div className="flex items-center justify-between px-2 py-1.5">
          <span className="text-sm font-semibold">{t('title')}</span>
        </div>
        {serverUnread > 0 ? (
          <DropdownMenuItem onClick={() => markAll.mutate()} disabled={markAll.isPending}>
            <CheckCheckIcon className="size-4" aria-hidden />
            {t('markAllRead')}
          </DropdownMenuItem>
        ) : null}
        <DropdownMenuSeparator />
        {!checkingAccess &&
          completed.map((row) => (
            <DropdownMenuItem
              key={row.id}
              data-unread="true"
              className="break-words font-semibold"
              onClick={() => {
                setOpen(false)
                router.push(
                  `/agents/${encodeURIComponent(row.agent_id)}/conversations/${encodeURIComponent(row.id)}`,
                )
              }}
            >
              {t('chatFinished', { title: row.title || t('unnamedChat'), agent: row.agent.name })}
            </DropdownMenuItem>
          ))}
        {list.isError ? (
          <p role="alert" className="px-2 py-3 text-sm text-muted-foreground">
            {t('loadFailed')}
          </p>
        ) : list.isPending || checkingAccess ? (
          <p className="px-2 py-3 text-sm text-muted-foreground">{t('loading')}</p>
        ) : items.length === 0 ? (
          completed.length ? null : (
            <p className="px-2 py-3 text-sm text-muted-foreground">{t('empty')}</p>
          )
        ) : (
          items.map((item) => (
            <DropdownMenuItem
              key={item.id}
              onClick={() => select(item)}
              className="flex flex-col items-start gap-0.5"
              data-notification-id={item.id}
              data-unread={item.read_at ? undefined : 'true'}
            >
              <span className={cn('text-sm', !item.read_at && 'font-semibold')}>
                {!item.read_at ? <span className="sr-only">{t('unreadMark')} </span> : null}
                {notificationText(item, t)}
              </span>
              <span className="text-xs text-muted-foreground">
                {format.relativeTime(new Date(item.created_at), new Date())}
              </span>
            </DropdownMenuItem>
          ))
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
