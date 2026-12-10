'use client'

import { useEffect, useRef, useState } from 'react'
import { MoreHorizontalIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { readRoomMarkToken, markRoomWindow } from '@/components/chat/presets/room-history-access'

export function RoomReadMenu({ roomId, name }: { roomId: string; name: string }) {
  const t = useTranslations('roomsList')
  const fetching = useRef<AbortController | null>(null)
  const sending = useRef<AbortController | null>(null)
  const [token, setToken] = useState<string | null>(null)
  useEffect(
    () => () => {
      fetching.current?.abort()
      sending.current?.abort()
    },
    [roomId],
  )

  function toggle(open: boolean) {
    fetching.current?.abort()
    setToken(null)
    if (!open) return
    const reader = new AbortController()
    fetching.current = reader
    void readRoomMarkToken(roomId, reader.signal)
      .then((token) => {
        if (!reader.signal.aborted && token) setToken(token)
      })
      .catch(() => {
        if (!reader.signal.aborted) toast.error(t('markReadFailed'))
      })
  }

  async function mark() {
    if (!token || sending.current) return
    const writer = new AbortController()
    sending.current = writer
    try {
      await markRoomWindow(roomId, token, writer.signal)
      if (!writer.signal.aborted) toast.success(t('markedRead'))
    } catch {
      if (!writer.signal.aborted) toast.error(t('markReadFailed'))
    } finally {
      sending.current = null
    }
  }
  return (
    <DropdownMenu onOpenChange={toggle}>
      <DropdownMenuTrigger
        render={
          <Button
            type="button"
            size="icon-sm"
            variant="ghost"
            className="absolute end-2 top-2"
            aria-label={t('actions', { name })}
          />
        }
      >
        <MoreHorizontalIcon aria-hidden="true" />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuItem disabled={!token} onClick={() => void mark()}>
          {t('markRead')}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
