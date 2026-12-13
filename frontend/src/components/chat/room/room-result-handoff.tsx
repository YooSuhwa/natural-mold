import { useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import type { RoomCommand } from '@/lib/ag-ui/room-command'
import type {
  RoomRosterEntry,
  RoomTimelineAssignment,
  RoomTimelineItem,
} from '@/lib/ag-ui/room-types'
import { useRoomParticipantLabel } from './room-author-label'

type Assign = Extract<RoomCommand, { operation: 'room_assign' }>
type Purpose = NonNullable<Assign['handoff']>['purpose']
const purposes = ['investigate', 'draft', 'review', 'aggregate'] as const
export type HandoffAction = (command: Assign, key: string) => Promise<void>

export function RoomResultHandoff({
  assignment,
  item,
  items,
  participants,
  submit,
}: {
  assignment: RoomTimelineAssignment
  item: RoomTimelineItem
  items: readonly RoomTimelineItem[]
  participants: readonly RoomRosterEntry[]
  submit: HandoffAction
}) {
  const t = useTranslations('roomTimeline.assignments.handoff')
  const label = useRoomParticipantLabel()
  const [selected, setSelected] = useState<string[]>([])
  const [agent, setAgent] = useState('')
  const [purpose, setPurpose] = useState<Purpose>('review')
  const [state, setState] = useState<'idle' | 'sending' | 'error' | 'sent'>('idle')
  const receipt = useRef<{ choice: string; key: string } | null>(null)
  const candidates = participants.filter((p) => p.kind === 'agent' && p.canRequest)
  const available = items.filter(
    (r) => r.kind === 'result' && r.status === 'published' && r.id !== item.id && r.body,
  )
  if (
    !assignment.canHandoff ||
    item.status !== 'published' ||
    item.kind !== 'result' ||
    !candidates.length
  )
    return null
  async function handoff() {
    if (!candidates.some((c) => c.id === agent) || state === 'sending' || state === 'sent') return
    const materials = available
      .filter((r) => selected.includes(r.id))
      .map((r) => ({ resultId: r.id, version: r.resultVersion ?? r.version }))
    if (materials.length !== selected.length) {
      setSelected([])
      setState('error')
      return
    }
    const choice = JSON.stringify([assignment.id, item.id, item.version, agent, purpose, materials])
    if (receipt.current?.choice !== choice) receipt.current = { choice, key: crypto.randomUUID() }
    setState('sending')
    try {
      await submit(
        {
          operation: 'room_assign',
          taskId: assignment.taskId,
          expectedAssignmentId: assignment.id,
          agentId: agent,
          handoff: {
            resultId: item.id,
            version: item.resultVersion ?? item.version,
            purpose,
            ...(materials.length ? { materials } : {}),
          },
        },
        receipt.current.key,
      )
      setState('sent')
    } catch {
      setState('error')
    }
  }
  return (
    <details>
      <summary className="cursor-pointer text-sm font-medium">{t('action')}</summary>
      <div className="grid gap-2 pt-2">
        <label className="grid gap-1 text-sm">
          {t('recipient')}
          <select
            className="min-w-0 rounded-md border bg-background p-2"
            value={agent}
            disabled={state === 'sending' || state === 'sent'}
            onChange={(e) => {
              setAgent(e.target.value)
              setState('idle')
            }}
          >
            <option value="">{t('choose')}</option>
            {candidates.map((p) => (
              <option key={p.id} value={p.id}>
                {label(p, participants)}
              </option>
            ))}
          </select>
        </label>
        <label className="grid gap-1 text-sm">
          {t('purpose')}
          <select
            className="min-w-0 rounded-md border bg-background p-2"
            value={purpose}
            disabled={state === 'sending' || state === 'sent'}
            onChange={(e) => {
              const selected = purposes.find((p) => p === e.target.value)
              if (selected) {
                setPurpose(selected)
                if (!agent && selected === 'aggregate')
                  setAgent(candidates.find((p) => p.isTeamLead)?.id ?? '')
                setState('idle')
              }
            }}
          >
            {purposes.map((p) => (
              <option key={p} value={p}>
                {t(p)}
              </option>
            ))}
          </select>
        </label>
        {available.length > 0 && (
          <fieldset className="grid gap-1 text-sm">
            <legend>{t('materials')}</legend>
            {available.map((r) => (
              <label key={r.id} className="flex items-start gap-2">
                <input
                  type="checkbox"
                  aria-label={r.body || t('materials')}
                  checked={selected.includes(r.id)}
                  disabled={
                    state === 'sending' ||
                    state === 'sent' ||
                    (!selected.includes(r.id) && selected.length >= 15)
                  }
                  onChange={(event) => {
                    const checked = event.target.checked
                    setSelected((prev) =>
                      checked ? [...prev, r.id] : prev.filter((id) => id !== r.id),
                    )
                    setState('idle')
                  }}
                />
                <span className="line-clamp-2">{r.body}</span>
              </label>
            ))}
          </fieldset>
        )}
        <Button
          type="button"
          size="sm"
          className="justify-self-start"
          disabled={!agent || state === 'sending' || state === 'sent'}
          onClick={() => void handoff()}
        >
          {t('confirm')}
        </Button>
        {state === 'error' && <p role="alert">{t('error')}</p>}
        {state === 'sent' && <p role="status">{t('sent')}</p>}
      </div>
    </details>
  )
}
