'use client'

import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { ArrowLeftIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { resolveRoomEntry } from '../presets/room-entry'
import { roomViewLocation, type RoomAnchor } from '@/lib/rooms/room-view-location'
import { useRoomMessageWindow } from './room-message-window'
import { useRoomViewRestore } from './room-view-restore'
import { readThreadPage } from '../presets/room-history-access'
import type { RoomTimelineState } from '@/lib/ag-ui/room-store'
import type { RoomPage, RoomTimelineAssignment, RoomTimelineMessage } from '@/lib/ag-ui/room-types'
import { RoomMessageRow } from './room-rows'
import type { HandoffAction } from './room-result-handoff'
import { useRoomNoticeReceipt } from './room-notice-receipt'
import { useRoomReadVisibility } from './room-read-visibility'

type Direction = 'before' | 'after' | 'around'
interface Props {
  roomId: string
  threadId: string
  locationScope?: string | null
  notice?: string | null
  anchor: string | null
  live: RoomTimelineState
  canPost: boolean
  close: () => void
  assignment: (id: string) => void
  onHandoff?: HandoffAction
  openFile: (id: string) => void
  composer: (
    target: RoomTimelineMessage,
    assignments: readonly RoomTimelineAssignment[],
    reset: () => void,
  ) => ReactNode
}

export function RoomThreadPanel({
  roomId,
  threadId,
  anchor,
  locationScope,
  notice,
  live,
  canPost,
  close,
  assignment,
  openFile,
  onHandoff,
  composer,
}: Props) {
  const t = useTranslations('roomThread')
  const [page, setPage] = useState<RoomPage | null>(null)
  const [pageGeneration, setPageGeneration] = useState<number | null>(null)
  const [origin, setOrigin] = useState<RoomTimelineMessage | undefined>()
  const [status, setStatus] = useState<'loading' | 'retrying' | 'ready' | 'error'>('loading')
  const failure = status === 'error'
  const loading = status === 'loading' || status === 'retrying'
  const [missing, setMissing] = useState(false)
  const [request, setRequest] = useState<{ direction: Direction; value: string } | null>(null)
  const [entry, setEntry] = useState<RoomAnchor>()
  const [targetId, setTargetId] = useState<string | null>(null)
  const threadMessages = new Set(
    live.messages.filter((m) => m.threadId === threadId).map((m) => m.id),
  )
  threadMessages.add(threadId)
  const peerActivity = JSON.stringify(
    live.assignments
      .filter((a) => threadMessages.has(a.messageId) && a.peerExchanges?.length)
      .map((a) => [a.id, a.version, a.peerExchanges]),
  )
  const root = useRef<HTMLElement>(null)
  const scroller = useRef<HTMLDivElement>(null)
  useRoomViewRestore(root, locationScope, entry, threadId)
  useRoomNoticeReceipt(
    root,
    roomId,
    notice ?? null,
    anchor,
    !loading &&
      !failure &&
      live.status === 'ready' &&
      !!page?.messages.some(
        (m) => m.id === anchor && (m.state === 'posted' || m.state === 'edited'),
      ),
  )
  useRoomReadVisibility(
    root,
    roomId,
    page?.cursor ?? null,
    !loading && !failure && live.status === 'ready',
    threadId,
  )

  useEffect(() => {
    const controller = new AbortController()
    const onAdmissionWait = () => {
      setPage(null)
      setOrigin(undefined)
      setMissing(false)
      setStatus('retrying')
    }
    const read = (
      position: Parameters<typeof readThreadPage>[2],
      options?: Parameters<typeof readThreadPage>[4],
    ) =>
      readThreadPage(roomId, threadId, position, controller.signal, { ...options, onAdmissionWait })
    const reader = (id?: string, firstUnread?: boolean) =>
      read(id ? { direction: 'around', value: id } : null, { firstUnread })
    const initial =
      !request && locationScope
        ? resolveRoomEntry(roomViewLocation(locationScope, threadId), anchor, reader)
        : null
    void (
      initial ??
      read(request ?? (anchor ? { direction: 'around', value: anchor } : null)).then((page) => ({
        page,
        anchor: undefined,
      }))
    )
      .then(async (resolved) => {
        const { page: result, anchor: restore } = resolved
        const root =
          result.messages.find((m) => m.id === threadId) ??
          (
            await read(
              { direction: 'around', value: threadId },
              { limit: 1, viewerCursor: result.cursor },
            )
          ).messages[0]
        if (controller.signal.aborted) return
        setEntry(restore)
        setOrigin(root)
        setPageGeneration(live.resetGeneration)
        setPage(result)
        setMissing('missing' in resolved && resolved.missing === true)
        setStatus('ready')
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setOrigin(undefined)
          setPage(null)
          setStatus('error')
        }
      })
    return () => controller.abort()
  }, [roomId, threadId, request, locationScope, anchor, peerActivity, live.resetGeneration])
  const positionedPage = useRef<string | null>(null)
  useLayoutEffect(() => {
    if (!page || !scroller.current || entry) return
    const positionKey = JSON.stringify([roomId, threadId, request])
    if (positionedPage.current === positionKey) return
    positionedPage.current = positionKey
    const region = scroller.current
    if (request?.direction === 'around') {
      const row = region.querySelector<HTMLElement>(
        `[data-moldy-message-id="${CSS.escape(request.value)}"]`,
      )
      if (row)
        region.scrollTop += row.getBoundingClientRect().top - region.getBoundingClientRect().top
    } else region.scrollTop = request?.direction === 'after' ? 0 : region.scrollHeight
  }, [page, request, entry, roomId, threadId])
  function go(direction: Direction, value: string | null | undefined) {
    if (!value) return
    setStatus('loading')
    setRequest({ direction, value })
  }
  // Keep edits from the live room. A fixed historical page never moves on a new post.
  const activeMessages = new Map(
    live.messages.filter((m) => m.threadId === threadId).map((m) => [m.id, m]),
  )
  const rows = (page?.messages ?? []).map((m) => {
    const current = activeMessages.get(m.id)
    return current && current.version > m.version ? current : m
  })
  // Only append after a common boundary. If an older thread has no common row,
  // offer the newly arrived reply as its own authorized around-page.
  const tail = rows.at(-1)
  const liveThread = [...activeMessages.values()]
  const boundary = tail ? liveThread.findIndex((m) => m.id === tail.id) : -1
  if (page && !page.afterCursor && boundary >= 0) rows.push(...liveThread.slice(boundary + 1))
  const windowed = useRoomMessageWindow(rows, root)
  const latest = liveThread.at(-1)
  const olderTail = page?.messages.at(-1)
  const jumpLatest =
    latest &&
    olderTail &&
    !rows.some((m) => m.id === latest.id) &&
    latest.createdAt >= olderTail.createdAt
  const targets = new Map(rows.map((m) => [m.id, m]))
  const reply = targetId ? targets.get(targetId) : (activeMessages.get(threadId) ?? origin)
  const scopedAssignments = pageGeneration === live.resetGeneration ? page?.assignments : undefined
  const assignments = new Map((scopedAssignments ?? []).map((a) => [a.id, a]))
  for (const a of live.assignments)
    if (targets.has(a.messageId) && a.version >= (assignments.get(a.id)?.version ?? 0)) {
      const historical = assignments.get(a.id)
      const details =
        historical?.version === a.version
          ? new Map(historical.peerExchanges?.map((exchange) => [exchange.id, exchange]))
          : undefined
      assignments.set(a.id, {
        ...a,
        peerExchanges: a.peerExchanges?.map((exchange) => {
          const saved = details?.get(exchange.id)
          return saved &&
            saved.replied === exchange.replied &&
            saved.late === exchange.late &&
            saved.detailAssignmentId === exchange.detailAssignmentId
            ? { ...exchange, question: saved.question, reply: saved.reply }
            : exchange
        }),
      })
    }
  const work = [...assignments.values()]
  const items = new Map((page?.items ?? []).map((item) => [item.id, item]))
  for (const item of live.items)
    if (
      item.assignmentId &&
      assignments.has(item.assignmentId) &&
      item.version >= (items.get(item.id)?.version ?? 0)
    )
      items.set(item.id, item)
  const workItems = [...items.values()]

  function jump(id: string) {
    const row = scroller.current?.querySelector<HTMLElement>(
      `[data-moldy-message-id="${CSS.escape(id)}"]`,
    )
    if (row) {
      row.scrollIntoView({ block: 'nearest' })
      row.focus({ preventScroll: true })
    } else go('around', id)
  }
  return (
    <aside
      ref={root}
      aria-label={t('title')}
      className="moldy-panel flex h-full min-h-0 min-w-0 flex-col"
      onKeyDown={(e) => {
        if (e.key === 'Escape' && !e.defaultPrevented) {
          e.preventDefault()
          close()
        }
      }}
    >
      <header className="flex items-center gap-2 border-b p-2">
        <Button
          type="button"
          size="icon-sm"
          variant="ghost"
          onClick={close}
          aria-label={t('close')}
        >
          <ArrowLeftIcon aria-hidden="true" />
        </Button>
        <h2 className="font-medium">{t('title')}</h2>
      </header>
      <div
        tabIndex={0}
        ref={scroller}
        data-room-read-viewport
        role="region"
        aria-label={t('replies')}
        aria-busy={loading}
        className="min-h-0 flex-1 overflow-y-auto px-3 py-2"
      >
        {failure && <p role="status">{t('unavailable')}</p>}
        {status === 'retrying' && <p role="status">{t('retrying')}</p>}
        {!failure && missing && <p role="status">{t('missingMessage')}</p>}
        {(page?.nextCursor || windowed.before) && (
          <Button
            size="sm"
            variant="ghost"
            disabled={loading}
            onClick={() =>
              windowed.before ? windowed.shift('before') : go('before', page?.nextCursor)
            }
          >
            {t('older')}
          </Button>
        )}
        {windowed.rows.map((m) => (
          <RoomMessageRow
            key={m.id}
            roomId={roomId}
            message={m}
            highlighted={m.id === anchor}
            participants={page?.participants ?? []}
            assignments={work}
            items={workItems}
            replyTarget={m.replyToId ? targets.get(m.replyToId) : undefined}
            onJumpMessage={jump}
            onReply={canPost ? () => setTargetId(m.id) : undefined}
            onOpenFile={openFile}
            onHandoff={onHandoff}
            foldPeerExchanges
            onOpenAssignment={assignment}
          />
        ))}
        {(page?.afterCursor || windowed.after) && (
          <Button
            size="sm"
            variant="ghost"
            disabled={loading}
            onClick={() =>
              windowed.after ? windowed.shift('after') : go('after', page?.afterCursor)
            }
          >
            {t('newer')}
          </Button>
        )}
        {jumpLatest && (
          <Button
            size="sm"
            variant="ghost"
            disabled={loading}
            onClick={() => go('around', latest.id)}
          >
            {t('latest')}
          </Button>
        )}
      </div>
      {status === 'ready' &&
        reply &&
        (reply.state === 'posted' || reply.state === 'edited') &&
        composer(reply, work, () => setTargetId(null))}
    </aside>
  )
}
