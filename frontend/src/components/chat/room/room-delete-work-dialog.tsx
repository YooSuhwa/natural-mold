import { useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import {
  AlertDialog,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import type { RoomRosterEntry, RoomTimelineAssignment } from '@/lib/ag-ui/room-types'
import { useRoomParticipantLabel } from './room-author-label'

interface Props {
  confirmed: boolean
  assignments: readonly RoomTimelineAssignment[]
  participants: readonly RoomRosterEntry[]
  dismiss: () => void
  verify: () => Promise<void>
  stop: (assignmentId: string, key: string) => Promise<void>
}

/** Each button remembers only its own work attempt and command UUID across response loss. */
function StopAttempt({
  assignment,
  label,
  stop,
}: {
  assignment: RoomTimelineAssignment
  label: string
  stop: Props['stop']
}) {
  const t = useTranslations('roomTimeline.deleteWork')
  const commandId = useRef<string | null>(null)
  const inFlight = useRef(false)
  const [state, setState] = useState<'ready' | 'pending' | 'error'>('ready')
  async function send() {
    if (inFlight.current) return
    inFlight.current = true
    commandId.current ??= crypto.randomUUID()
    setState('pending')
    try {
      await stop(assignment.id, commandId.current)
    } catch {
      inFlight.current = false
      setState('error')
    }
  }
  return (
    <li
      data-room-delete-work-assignment={assignment.id}
      className="flex flex-wrap items-center justify-between gap-2"
    >
      <span className="text-sm">{t('attempt', { name: label, number: assignment.attemptNo })}</span>
      <Button
        type="button"
        size="sm"
        variant="destructive"
        data-room-action="stop-deleted-work"
        aria-label={t('stopLabel', { name: label, number: assignment.attemptNo })}
        disabled={state === 'pending'}
        onClick={() => {
          void send()
        }}
      >
        {t('stop')}
      </Button>
      {state === 'error' && (
        <span className="w-full text-sm text-destructive" role="alert">
          {t('stopError')}
        </span>
      )}
    </li>
  )
}

export function RoomDeleteWorkPrompt({
  confirmed,
  assignments,
  participants,
  dismiss,
  verify,
  stop,
}: Props) {
  const t = useTranslations('roomTimeline.deleteWork')
  const participantLabel = useRoomParticipantLabel()
  const keep = useRef<HTMLButtonElement>(null)
  const checking = useRef(false)
  const [status, setStatus] = useState<'ready' | 'pending' | 'error'>('ready')
  async function checkReceipt() {
    if (checking.current) return
    checking.current = true
    setStatus('pending')
    try {
      await verify()
      setStatus('ready')
    } catch {
      setStatus('error')
    } finally {
      checking.current = false
    }
  }
  if (!confirmed)
    return (
      <div className="flex flex-wrap items-center gap-2 p-3">
        <Button
          type="button"
          variant="outline"
          data-room-action="verify-deleted-work"
          disabled={status === 'pending'}
          onClick={() => {
            void checkReceipt()
          }}
        >
          {t('verify')}
        </Button>
        <Button type="button" variant="ghost" onClick={dismiss}>
          {t('dismiss')}
        </Button>
        {status === 'error' && (
          <span role="alert" className="text-sm text-destructive">
            {t('verifyError')}
          </span>
        )}
      </div>
    )
  return (
    <AlertDialog
      open
      onOpenChange={(open) => {
        if (!open) dismiss()
      }}
    >
      <AlertDialogContent data-room-delete-work initialFocus={keep}>
        <AlertDialogHeader>
          <AlertDialogTitle>{t('title')}</AlertDialogTitle>
          <AlertDialogDescription>{t('description')}</AlertDialogDescription>
        </AlertDialogHeader>
        <ul className="grid gap-2">
          {assignments.map((assignment) => (
            <StopAttempt
              key={assignment.id}
              assignment={assignment}
              label={participantLabel(assignment.assignee, participants)}
              stop={stop}
            />
          ))}
        </ul>
        <AlertDialogFooter>
          <Button
            ref={keep}
            type="button"
            data-room-action="keep-deleted-work"
            variant="outline"
            onClick={dismiss}
          >
            {t('keep')}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
