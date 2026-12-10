import { useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import type { RoomTimelineMessage } from '@/lib/ag-ui/room-types'

const reasons = ['personal_data', 'inappropriate', 'other'] as const
export type RoomHideReason = (typeof reasons)[number]

export interface RoomMessageActions {
  onReply?: (message: RoomTimelineMessage) => void
  onEdit?: (message: RoomTimelineMessage, text: string, requestId: string) => Promise<void>
  onDelete?: (message: RoomTimelineMessage, requestId: string) => Promise<void>
  onHide?: (
    message: RoomTimelineMessage,
    reason: RoomHideReason,
    requestId: string,
  ) => Promise<void>
}

type Mutation = 'edit' | 'delete' | 'hide'

export function RoomRowActions({
  message,
  onReply,
  onEdit,
  onDelete,
  onHide,
  onConfirmed,
}: RoomMessageActions & {
  message: RoomTimelineMessage
  onConfirmed: () => void
}) {
  const t = useTranslations('roomTimeline.message')
  const [mode, setMode] = useState<Mutation | null>(null)
  const [draft, setDraft] = useState('')
  const [reason, setReason] = useState<RoomHideReason | ''>('')
  const [pending, setPending] = useState(false)
  const [failed, setFailed] = useState(false)
  const inFlight = useRef(false)
  const last = useRef<{ mode: Mutation; payload: string; id: string } | null>(null)
  const mine = message.author.kind === 'user' && message.author.isSelf
  const edit = mine && message.canEdit && onEdit
  const remove = mine && message.canDelete && onDelete
  const hide = message.canHide && onHide
  const allowed = { edit, delete: remove, hide }
  const selected = mode && allowed[mode] ? mode : null

  function select(action: Mutation) {
    setDraft(action === 'edit' ? (message.body ?? '') : '')
    setReason('')
    setFailed(false)
    setMode(action)
  }

  async function submit() {
    if (!selected || inFlight.current) return
    const payload = selected === 'edit' ? draft : selected === 'hide' ? reason : ''
    if ((selected === 'edit' && !draft.trim()) || (selected === 'hide' && !reason)) return
    if (last.current?.mode !== selected || last.current.payload !== payload) {
      last.current = { mode: selected, payload, id: crypto.randomUUID() }
    }
    const { id } = last.current
    inFlight.current = true
    setPending(true)
    setFailed(false)
    try {
      if (selected === 'edit' && edit) await edit(message, draft, id)
      if (selected === 'delete' && remove) await remove(message, id)
      if (selected === 'hide' && hide && reason) await hide(message, reason, id)
      last.current = null
      setDraft('')
      onConfirmed()
    } catch {
      setFailed(true)
    } finally {
      inFlight.current = false
      setPending(false)
    }
  }

  if (selected)
    return (
      <form
        className="mt-1 grid w-full min-w-0 max-w-md gap-2 rounded-md border p-2"
        onSubmit={(event) => {
          event.preventDefault()
          void submit()
        }}
      >
        {selected === 'edit' && (
          <label className="grid gap-1 text-xs font-medium">
            {t('edit')}
            <Textarea
              data-room-edit-text
              value={draft}
              disabled={pending}
              onChange={(event) => setDraft(event.target.value)}
            />
          </label>
        )}
        {selected === 'hide' && (
          <label className="grid gap-1 text-xs font-medium">
            {t('reason')}
            <select
              required
              data-room-hide-reason
              className="h-8 rounded-md border bg-background px-2 text-sm"
              value={reason}
              disabled={pending}
              onChange={(event) =>
                setReason(reasons.find((value) => value === event.target.value) ?? '')
              }
            >
              <option value="">{t('selectReason')}</option>
              {reasons.map((value) => (
                <option key={value} value={value}>
                  {t(`reasons.${value}`)}
                </option>
              ))}
            </select>
          </label>
        )}
        {selected === 'delete' && <p className="text-sm">{t('deletePrompt')}</p>}
        {failed && (
          <p role="alert" className="text-xs text-destructive">
            {t('failed')}
          </p>
        )}
        <div className="flex flex-wrap gap-1">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={pending}
            onClick={() => {
              setDraft('')
              setReason('')
              setMode(null)
            }}
          >
            {t('cancel')}
          </Button>
          <Button
            type="submit"
            variant={selected === 'edit' ? 'default' : 'destructive'}
            size="sm"
            data-room-action={selected === 'edit' ? 'save' : `confirm-${selected}`}
            disabled={
              pending || (selected === 'edit' && !draft.trim()) || (selected === 'hide' && !reason)
            }
          >
            {t(selected === 'edit' ? 'save' : selected)}
          </Button>
        </div>
      </form>
    )

  return (
    <div className="flex flex-wrap items-center gap-0.5 text-muted-foreground">
      {onReply && (
        <Button
          type="button"
          size="xs"
          variant="ghost"
          data-room-action="reply"
          onClick={() => onReply(message)}
        >
          {t('reply')}
        </Button>
      )}
      {edit && (
        <Button
          type="button"
          size="xs"
          variant="ghost"
          data-room-action="edit"
          onClick={() => select('edit')}
        >
          {t('edit')}
        </Button>
      )}
      {remove && (
        <Button
          type="button"
          size="xs"
          variant="ghost"
          data-room-action="delete"
          onClick={() => select('delete')}
        >
          {t('delete')}
        </Button>
      )}
      {hide && (
        <Button
          type="button"
          size="xs"
          variant="ghost"
          data-room-action="hide"
          onClick={() => select('hide')}
        >
          {t('hide')}
        </Button>
      )}
    </div>
  )
}
