'use client'

import { useEffect, useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { roomFilesApi } from '@/lib/api/room-files'
import type { RoomFileVersion } from '@/lib/types/room-file'

interface Props {
  roomId: string
  version: RoomFileVersion
  disabled?: boolean
  onPendingChange?: (pending: boolean) => void
  onError?: (error: unknown) => void
}

export function RoomFileDownload({ roomId, version, disabled, onPendingChange, onError }: Props) {
  const t = useTranslations('roomFiles')
  const [pending, setPending] = useState(false)
  const [failed, setFailed] = useState(false)
  const active = useRef<AbortController | null>(null)
  useEffect(() => () => active.current?.abort(), [])

  async function download() {
    if (active.current || disabled) return
    const controller = new AbortController()
    active.current = controller
    setPending(true)
    setFailed(false)
    onPendingChange?.(true)
    try {
      const blob = await roomFilesApi.download(roomId, version, controller.signal)
      if (controller.signal.aborted) return
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = version.name
      document.body.append(link)
      link.click()
      link.remove()
      setTimeout(() => URL.revokeObjectURL(url), 0)
    } catch (error) {
      if (!controller.signal.aborted) {
        setFailed(true)
        onError?.(error)
      }
    } finally {
      active.current = null
      if (!controller.signal.aborted) {
        setPending(false)
        onPendingChange?.(false)
      }
    }
  }

  return (
    <>
      <Button
        type="button"
        variant="ghost"
        size="sm"
        disabled={disabled || pending}
        onClick={download}
      >
        {t('download')}
      </Button>
      {failed && (
        <p role="alert" className="text-sm text-destructive">
          {t('downloadFailed')}
        </p>
      )}
    </>
  )
}
