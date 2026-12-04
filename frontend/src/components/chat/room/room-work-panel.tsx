'use client'

import { useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { DialogShell } from '@/components/shared/dialog-shell'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { Button } from '@/components/ui/button'
import { openRoomWorkTarget } from '@/features/rooms/room-panel-navigation'
import type { RoomCommand, RoomRosterEntry } from '@/lib/ag-ui/room-types'
import { RoomWorkNoticeTarget, type WorkNoticeTarget } from './room-work-notice-target'
import { useRoomWorkItems, useRoomProposal } from '@/lib/hooks/use-rooms'
import type { RoomWorkGroup, RoomWorkItem } from '@/lib/types/room-work'
import { BuildRoomAgent, BuilderReturnChoice } from './room-builder-return'
import { RoomRoutingChoice } from './room-routing-choice'
import { useRoomParticipantLabel } from './room-author-label'

type Submit = (command: RoomCommand, key: string) => Promise<void>
type PanelProps = { roomId: string; participants: readonly RoomRosterEntry[]; submit: Submit }
type Choice = 'accept' | 'reject' | 'retry' | 'failure'
const pageSize = 12

function WorkRow({
  item,
  roomId,
  participants,
  submit,
  refresh,
  receipt,
}: PanelProps & {
  receipt?: WorkNoticeTarget
  item: RoomWorkItem
  refresh: () => Promise<unknown>
}) {
  const t = useTranslations('roomWork')
  const label = useRoomParticipantLabel()
  const [pending, setPending] = useState(false)
  const [failed, setFailed] = useState(false)
  const sending = useRef(false)
  const keys = useRef(new Map<Choice, string>())
  const offer = item.proposal
  async function decide(choice: Choice) {
    if (sending.current) return
    const target = { taskId: item.task_id, expectedAssignmentId: item.assignment_id }
    let command: RoomCommand
    if ((choice === 'accept' || choice === 'reject') && offer && item.kind === 'proposal')
      command = {
        operation: 'room_decide_assignment',
        ...target,
        proposalId: item.target_id,
        decision: choice,
      }
    else if (
      (choice === 'retry' || choice === 'failure') &&
      item.kind === 'result_unknown' &&
      item.assignment_id
    )
      command = {
        operation: 'room_confirm',
        taskId: item.task_id,
        expectedAssignmentId: item.assignment_id,
        decision: choice,
      }
    else return
    sending.current = true
    setPending(true)
    setFailed(false)
    const key = keys.current.get(choice) ?? crypto.randomUUID()
    keys.current.set(choice, key)
    try {
      await submit(command, key)
      await refresh()
    } catch {
      setFailed(true)
      await refresh()
    } finally {
      sending.current = false
      setPending(false)
    }
  }
  const open = (detail: boolean) =>
    openRoomWorkTarget(roomId, item.thread_id, item.message_id, detail ? item.assignment_id : null)
  return (
    <li className="space-y-2 border-t py-3" data-room-work-target={item.target_id}>
      <p className="text-sm font-medium wrap-anywhere">
        {receipt &&
        item.kind === 'proposal' &&
        item.target_id === receipt.item &&
        item.message_id === receipt.message ? (
          <RoomWorkNoticeTarget roomId={roomId} receipt={receipt}>
            {item.message_label}
          </RoomWorkNoticeTarget>
        ) : (
          item.message_label
        )}
      </p>
      <p className="text-sm text-muted-foreground">
        {t('kind.' + item.kind)}
        {item.assignee &&
          item.attempt_no &&
          ' · ' +
            t('assignee', { name: label(item.assignee, participants), attempt: item.attempt_no })}
      </p>
      {item.routing_choices && (
        <RoomRoutingChoice
          roomId={roomId}
          taskId={item.task_id}
          choices={item.routing_choices}
          participants={participants}
          submit={submit}
          refresh={refresh}
        />
      )}
      {offer && (
        <div className="moldy-muted-panel space-y-1 p-3 text-sm">
          <p>{t('target', { name: label(offer.target, participants) })}</p>
          {offer.execution.map((e, index) => (
            <p key={index}>
              {t('execution', {
                mode: t(e.identity_mode),
                models: e.models,
                tools: e.tools,
                servers: e.mcp_servers,
                skills: e.skills,
              })}
            </p>
          ))}
          <p>{t(offer.zero_cost ? 'zeroCost' : 'unknownCost')}</p>
          {offer.max_cost_usd !== null && <p>{t('budget', { limit: offer.max_cost_usd })}</p>}
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="ghost" onClick={() => open(false)}>
          {t('thread')}
        </Button>
        {item.detail_allowed && item.assignment_id && (
          <Button size="sm" variant="outline" onClick={() => open(true)}>
            {t('detail')}
          </Button>
        )}
        {item.can_build_agent && <BuildRoomAgent roomId={roomId} taskId={item.task_id} />}
        {offer && (
          <>
            <Button
              size="sm"
              variant="outline"
              disabled={pending}
              onClick={() => void decide('accept')}
            >
              {t('accept')}
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={pending}
              onClick={() => void decide('reject')}
            >
              {t('reject')}
            </Button>
          </>
        )}
        {item.kind === 'result_unknown' && (
          <>
            <Button
              size="sm"
              variant="outline"
              disabled={pending}
              onClick={() => void decide('failure')}
            >
              {t('failure')}
            </Button>
            {item.can_retry && (
              <Button
                size="sm"
                variant="outline"
                disabled={pending}
                onClick={() => void decide('retry')}
              >
                {t('retry')}
              </Button>
            )}
          </>
        )}
      </div>
      {failed && (
        <p role="alert" className="text-sm text-destructive">
          {t('decisionFailed')}
        </p>
      )}
    </li>
  )
}

function WorkGroup({
  group,
  query,
  offset,
  setOffset,
  ...props
}: PanelProps & {
  group: RoomWorkGroup
  query: ReturnType<typeof useRoomWorkItems>
  offset: number
  setOffset: (offset: number) => void
}) {
  const t = useTranslations('roomWork')
  const name = t('group.' + group)
  const page = query.data?.[group]
  const title = page ? t('count', { name, count: page.total }) : name
  return (
    <section className="space-y-2" aria-label={title}>
      <h3 className="font-medium">{title}</h3>
      {!page ? (
        <p role="status" className="text-sm text-muted-foreground">
          {t('loading')}
        </p>
      ) : (
        <>
          {page.total === 0 && <p className="text-sm text-muted-foreground">{t('empty')}</p>}
          <ul aria-label={title}>
            {page.items.map((item) => (
              <WorkRow
                key={item.kind + item.target_id}
                {...props}
                item={item}
                refresh={query.refetch}
              />
            ))}
          </ul>
          <div className="flex gap-2">
            {offset > 0 && (
              <Button
                size="sm"
                variant="ghost"
                onClick={() => setOffset(Math.max(0, offset - pageSize))}
              >
                {t('previous')}
              </Button>
            )}
            {offset + pageSize < page.total && (
              <Button size="sm" variant="ghost" onClick={() => setOffset(offset + pageSize)}>
                {t('next')}
              </Button>
            )}
          </div>
        </>
      )}
    </section>
  )
}

export function RoomProposalPanel({
  close,
  receipt,
  ...props
}: PanelProps & { close: () => void; receipt: WorkNoticeTarget }) {
  const t = useTranslations('roomWork')
  const query = useRoomProposal(props.roomId, receipt.item)
  return (
    <DialogShell
      open
      onOpenChange={(open) => {
        if (!open) close()
      }}
    >
      <DialogShell.Header title={t('kind.proposal')} />
      <DialogShell.Body>
        {query.isError ? (
          <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />
        ) : query.isPending ? (
          <p role="status">{t('loading')}</p>
        ) : query.data?.items.length ? (
          <ul>
            {query.data.items.map((item) => (
              <WorkRow
                key={item.target_id}
                {...props}
                receipt={receipt}
                item={item}
                refresh={query.refetch}
              />
            ))}
          </ul>
        ) : (
          <p role="status">{t('empty')}</p>
        )}
      </DialogShell.Body>
    </DialogShell>
  )
}

export function RoomWorkPanel({ close, ...props }: PanelProps & { close: () => void }) {
  const t = useTranslations('roomWork')
  const [offsets, setOffsets] = useState({ decisions: 0, waiting: 0, unassigned: 0 })
  const query = useRoomWorkItems(props.roomId, offsets, pageSize)
  return (
    <DialogShell
      open
      onOpenChange={(open) => {
        if (!open) close()
      }}
    >
      <DialogShell.Header title={t('title')} />
      <DialogShell.Body className="space-y-5">
        {!query.isError && <BuilderReturnChoice {...props} refresh={query.refetch} />}
        {query.isError ? (
          <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />
        ) : (
          (['decisions', 'waiting', 'unassigned'] as const).map((group) => (
            <WorkGroup
              key={group}
              group={group}
              query={query}
              offset={offsets[group]}
              setOffset={(offset) => setOffsets((previous) => ({ ...previous, [group]: offset }))}
              {...props}
            />
          ))
        )}
      </DialogShell.Body>
    </DialogShell>
  )
}
