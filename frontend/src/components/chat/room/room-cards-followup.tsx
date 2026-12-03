import { useId, useLayoutEffect, useRef, useState } from 'react'
import { MessageSquarePlusIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { ROOM_FOLLOWUP_TEXT_LIMIT } from '@/lib/ag-ui/room-command-limits'
import type { RoomTimelineAssignment } from '@/lib/ag-ui/room-types'
import { ApiError } from '@/lib/api/client'

export type RoomFollowupStatus = 'applied' | 'waiting' | 'held'

export type RoomFollowupAction = (
  assignment: RoomTimelineAssignment,
  text: string,
  clientRequestId: string,
) => Promise<RoomFollowupStatus>

function followupError(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 422) return 'blocked'
    if (error.status === 503 && error.code.includes('DETECTOR_UNAVAILABLE')) return 'unavailable'
    if ([403, 404, 409, 412].includes(error.status)) return 'changed'
  }
  return 'error'
}

export function RoomCardFollowup({
  assignment,
  name,
  newAttempt,
  onFollowup,
}: {
  assignment: RoomTimelineAssignment
  name: string
  newAttempt: boolean
  onFollowup: RoomFollowupAction
}) {
  const t = useTranslations('roomTimeline.assignments.followup')
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<ReturnType<typeof followupError> | null>(null)
  const input = useRef<HTMLTextAreaElement>(null)
  const button = useRef<HTMLButtonElement>(null)
  const live = useRef(false)
  const busy = useRef(false)
  const attempt = useRef<{ text: string; id: string } | null>(null)
  const formId = useId()
  const long = [...draft].length > ROOM_FOLLOWUP_TEXT_LIMIT

  useLayoutEffect(() => {
    live.current = true
    return () => {
      live.current = false
      attempt.current = null
    }
  }, [])

  useLayoutEffect(() => {
    if (editing) input.current?.focus()
  }, [editing])

  function close() {
    setEditing(false)
    setDraft('')
    setError(null)
    attempt.current = null
    button.current?.focus()
  }

  async function send() {
    if (busy.current || !draft.trim() || long) return
    if (attempt.current?.text !== draft) {
      attempt.current = { text: draft, id: crypto.randomUUID() }
    }
    busy.current = true
    setPending(true)
    setError(null)
    try {
      await onFollowup(assignment, draft, attempt.current.id)
      if (live.current) close()
    } catch (cause) {
      if (live.current) setError(followupError(cause))
    } finally {
      busy.current = false
      if (live.current) setPending(false)
    }
  }

  return (
    <div className="min-w-0">
      <Button
        ref={button}
        type="button"
        data-room-action="followup-assignment"
        variant="ghost"
        size="sm"
        aria-label={t(newAttempt ? 'newAttemptLabel' : 'openLabel', {
          name,
          number: assignment.attemptNo,
        })}
        aria-expanded={editing}
        aria-controls={editing ? formId : undefined}
        aria-disabled={pending || undefined}
        onClick={() => {
          if (busy.current) return
          if (editing) close()
          else setEditing(true)
        }}
      >
        <MessageSquarePlusIcon aria-hidden="true" />
        {t(newAttempt ? 'newAttempt' : 'open')}
      </Button>
      {editing && (
        <form
          id={formId}
          className="mt-1 grid w-full min-w-0 max-w-md gap-2"
          onSubmit={(event) => {
            event.preventDefault()
            void send()
          }}
        >
          {newAttempt && <p className="text-xs text-muted-foreground">{t('newAttemptHint')}</p>}
          <label className="grid gap-1 text-xs font-medium">
            {t('input')}
            <Textarea
              ref={input}
              data-room-followup-text
              value={draft}
              disabled={pending}
              aria-invalid={long || undefined}
              onChange={(event) => {
                setDraft(event.target.value)
                setError(null)
              }}
            />
          </label>
          {long && (
            <p role="alert" className="text-xs text-destructive">
              {t('tooLong', { limit: ROOM_FOLLOWUP_TEXT_LIMIT })}
            </p>
          )}
          {error && (
            <p role="alert" className="text-xs text-destructive">
              {t(error)}
            </p>
          )}
          <div className="flex flex-wrap gap-1">
            <Button variant="outline" size="sm" type="button" disabled={pending} onClick={close}>
              {t('cancel')}
            </Button>
            <Button
              type="submit"
              size="sm"
              data-room-action="send-followup"
              disabled={pending || long || !draft.trim()}
            >
              {t('send')}
            </Button>
          </div>
        </form>
      )}
    </div>
  )
}
