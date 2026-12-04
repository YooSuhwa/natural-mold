'use client'

import { useRef, type ReactNode } from 'react'
import { useRoomNoticeReceipt } from './room-notice-receipt'

export interface WorkNoticeTarget {
  notice: string
  item: string
  message: string
}

export function RoomWorkNoticeTarget({
  roomId,
  receipt,
  children,
}: {
  roomId: string
  receipt: WorkNoticeTarget
  children: ReactNode
}) {
  const target = useRef<HTMLSpanElement>(null)
  useRoomNoticeReceipt(target, roomId, receipt.notice, receipt.message, true, receipt.item)
  return (
    <span className="block" ref={target} data-room-notice-item={receipt.item}>
      {children}
    </span>
  )
}
