'use client'

import {
  useLayoutEffect,
  useId,
  useImperativeHandle,
  useRef,
  useState,
  type KeyboardEvent,
  type Ref,
} from 'react'
import { AtSignIcon, ArrowUpIcon, FileTextIcon, ReplyIcon, UsersIcon, XIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { ROOM_POST_LIMITS } from '@/lib/ag-ui/room-command-limits'
import { ApiError } from '@/lib/api/client'
import { RoomOutputFormatPicker, type RoomOutputFormat } from './room-composer-format'
import { RoomComposerPicker } from './room-composer-picker'
import {
  composerMentionQuery,
  roomOptions,
  selectionKey,
  type MentionQuery,
  type RoomComposerFile,
  type RoomComposerHandle,
  type RoomComposerParticipant,
  type RoomPostDraft,
  type RoomReplyTarget,
  type Selection,
  type Option,
} from './room-composer-types'

export type {
  RoomComposerFile,
  RoomComposerHandle,
  RoomComposerParticipant,
  RoomPostDraft,
  RoomReplyTarget,
} from './room-composer-types'

export interface RoomComposerProps {
  roomId: string
  participants: readonly RoomComposerParticipant[]
  files?: readonly RoomComposerFile[]
  replyTo: RoomReplyTarget | null
  onClearReply: () => void
  onPost: (draft: RoomPostDraft) => Promise<void>
  canRequest?: boolean
  connected?: boolean
  ref?: Ref<RoomComposerHandle>
}

function postError(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 422) return 'blocked'
    if (error.status === 503 && error.code.includes('DETECTOR_UNAVAILABLE')) return 'unavailable'
    if ([403, 404, 409, 412].includes(error.status)) return 'changed'
  }
  return 'error'
}

export function RoomComposer({
  roomId,
  participants,
  files,
  replyTo,
  onClearReply,
  onPost,
  canRequest = false,
  connected = true,
  ref,
}: RoomComposerProps) {
  const t = useTranslations('roomComposer')
  const [text, setText] = useState('')
  const [selected, setSelected] = useState<Selection[]>([])
  const [humansOnly, setHumansOnly] = useState(false)
  const [picker, setPicker] = useState<MentionQuery | 'manual' | null>(null)
  const [active, setActive] = useState(0)
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<ReturnType<typeof postError> | 'resultUnavailable' | null>(
    null,
  )
  const [format, setFormat] = useState<RoomOutputFormat>('none')
  const input = useRef<HTMLTextAreaElement>(null)
  const mounted = useRef(true)
  const online = useRef(connected)
  const busy = useRef(false)
  const composing = useRef(false)
  const attempt = useRef<{ signature: string; id: string } | null>(null)
  const listId = useId()
  const toggleId = useId()
  const selectedKeys = new Set(selected.map(selectionKey))
  const selectedFiles = selected.filter((entry) => entry.kind === 'file').length
  const fullFiles = selectedFiles >= ROOM_POST_LIMITS.files
  const fullRoster = selected.length - selectedFiles >= ROOM_POST_LIMITS.recipients
  const options = roomOptions(participants, files ?? [], canRequest, humansOnly).map(
    (option): Option => {
      if (option.disabled || selectedKeys.has(selectionKey(option))) return option
      if (fullFiles && option.kind === 'file') return { ...option, disabled: 'fileLimit' }
      if (fullRoster && option.kind !== 'file') return { ...option, disabled: 'recipientLimit' }
      return option
    },
  )
  const byId = new Map(options.map((option) => [selectionKey(option), option]))
  const query = picker && picker !== 'manual' ? picker.query.toLowerCase() : ''
  const available = options.filter(
    (option) =>
      !selectedKeys.has(selectionKey(option)) && option.label.toLowerCase().includes(query),
  )
  const index = Math.min(active, Math.max(0, available.length - 1))
  const stale = selected.some(
    (entry) => !byId.has(selectionKey(entry)) || byId.get(selectionKey(entry))?.disabled,
  )

  const canSelectFormat =
    files !== undefined &&
    !humansOnly &&
    selected.some((entry) => {
      const current = byId.get(selectionKey(entry))
      return current?.kind === 'agent' && !current.disabled
    })
  if (connected && !canSelectFormat && format !== 'none') {
    setFormat('none')
    setError('resultUnavailable')
  }
  const tooLong = text.length > ROOM_POST_LIMITS.text && [...text].length > ROOM_POST_LIMITS.text
  const warning = connected && stale ? 'staleHint' : tooLong ? 'textLimit' : error

  useLayoutEffect(() => {
    online.current = connected
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [connected])

  function pick(option: Option, trigger: MentionQuery | 'manual' | null) {
    if (busy.current || option.disabled) return
    if (!selectedKeys.has(selectionKey(option))) {
      setSelected((old) => [...old, { kind: option.kind, id: option.id }])
    }
    if (trigger && trigger !== 'manual') {
      setText(text.slice(0, trigger.start) + text.slice(trigger.end))
      requestAnimationFrame(() => input.current?.setSelectionRange(trigger.start, trigger.start))
    }
    setError(null)
    setPicker(null)
    input.current?.focus()
  }

  useImperativeHandle(ref, () => ({
    mention(participant) {
      const option = byId.get(selectionKey(participant))
      if (option) pick(option, null)
    },
    focus() {
      input.current?.focus()
    },
  }))

  async function submit() {
    if (!online.current || busy.current || stale || tooLong || !text.trim()) return
    const draft = {
      text,
      audience: humansOnly ? ('humans' as const) : ('room' as const),
      recipientIds: selected.flatMap(({ kind, id }) => (kind === 'file' ? [] : [{ kind, id }])),
      fileVersionIds: selected.filter((opt) => opt.kind === 'file').map((opt) => opt.id),
      replyToMessageId: replyTo?.id ?? null,
      ...(canSelectFormat && format !== 'none' ? { resultFileFormat: format } : {}),
    }
    const signature = JSON.stringify(draft)
    if (attempt.current?.signature !== signature)
      attempt.current = { signature, id: crypto.randomUUID() }
    busy.current = true
    setSending(true)
    setError(null)
    setPicker(null)
    try {
      await onPost({ ...draft, clientRequestId: attempt.current.id })
      if (!mounted.current || !online.current) return
      setText('')
      setSelected([])
      setFormat('none')
      onClearReply()
      attempt.current = null
      requestAnimationFrame(() => input.current?.focus())
    } catch (cause) {
      if (!mounted.current || !online.current) return
      if (
        format !== 'none' &&
        cause instanceof ApiError &&
        cause.code.includes('FILE') &&
        [403, 404, 409, 422].includes(cause.status)
      ) {
        setFormat('none')
        setError('resultUnavailable')
      } else {
        setError(postError(cause))
      }
    } finally {
      busy.current = false
      if (mounted.current) setSending(false)
    }
  }

  function handleKey(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (composing.current || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229)
      return
    if (picker !== null) {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        setPicker(null)
        return
      }
      if ((event.key === 'ArrowUp' || event.key === 'ArrowDown') && available.length) {
        event.preventDefault()
        const next =
          (index + (event.key === 'ArrowUp' ? -1 : 1) + available.length) % available.length
        setActive(next)
        document.getElementById(`${listId}-${next}`)?.scrollIntoView?.({ block: 'nearest' })
        return
      }
      if (event.key === 'Enter' && !event.shiftKey && available[index]) {
        event.preventDefault()
        pick(available[index], picker)
        return
      }
    }
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      void submit()
    }
  }

  return (
    <form
      aria-label={t('form')}
      className="space-y-2 border-t border-border bg-background p-3"
      onSubmit={(event) => {
        event.preventDefault()
        void submit()
      }}
    >
      {picker !== null && (
        <RoomComposerPicker
          roomId={roomId}
          listId={listId}
          options={available}
          active={index}
          onActive={setActive}
          onPick={(opt) => pick(opt, picker)}
        />
      )}
      {replyTo && (
        <div
          data-moldy-reply-to={replyTo.id}
          className="flex items-center gap-2 rounded-md border-l-2 border-primary bg-muted px-2 py-1 text-sm"
        >
          <ReplyIcon aria-hidden="true" className="size-4 shrink-0" />
          <span className="flex min-w-0 flex-1 flex-col">
            <span className="truncate font-medium">{t('reply', { name: replyTo.label })}</span>
            {replyTo.excerpt && (
              <span className="truncate text-xs text-muted-foreground">{replyTo.excerpt}</span>
            )}
          </span>
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            disabled={sending}
            onClick={onClearReply}
            aria-label={t('removeReply')}
          >
            <XIcon aria-hidden="true" />
          </Button>
        </div>
      )}
      {selected.length > 0 && (
        <div className="flex flex-wrap gap-1">
          {selected.map((entry) => {
            const key = selectionKey(entry)
            const choice = byId.get(key)
            const label = choice?.label ?? t('stale')
            return (
              <Button
                key={key}
                type="button"
                variant={choice && !choice.disabled ? 'secondary' : 'destructive'}
                size="xs"
                disabled={sending}
                data-moldy-recipient-id={choice && choice.kind !== 'file' ? choice.id : undefined}
                data-moldy-file-version-id={choice?.kind === 'file' ? choice.id : undefined}
                aria-label={t('remove', { name: label })}
                onClick={() => {
                  setSelected((old) => old.filter((s) => selectionKey(s) !== key))
                  setError(null)
                }}
              >
                {entry.kind === 'file' ? (
                  <FileTextIcon aria-hidden="true" />
                ) : (
                  <AtSignIcon aria-hidden="true" />
                )}
                <span className="truncate">{label}</span>
                <XIcon aria-hidden="true" />
              </Button>
            )
          })}
        </div>
      )}
      <Textarea
        ref={input}
        aria-label={t('input')}
        placeholder={t('placeholder')}
        rows={2}
        aria-controls={picker !== null ? listId : undefined}
        aria-autocomplete="list"
        aria-activedescendant={
          picker !== null && available.length ? `${listId}-${index}` : undefined
        }
        className="max-h-48 min-h-16 resize-y"
        value={text}
        disabled={sending}
        onChange={(event) => {
          setText(event.target.value)
          setPicker(composerMentionQuery(event.target.value, event.target.selectionStart))
          setActive(0)
          setError(null)
        }}
        onClick={(event) => {
          setPicker(composerMentionQuery(text, event.currentTarget.selectionStart))
          setActive(0)
        }}
        onKeyUp={(event) => {
          if (
            picker !== 'manual' &&
            ['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)
          ) {
            const { selectionStart, selectionEnd } = event.currentTarget
            setPicker(
              selectionStart === selectionEnd ? composerMentionQuery(text, selectionStart) : null,
            )
            setActive(0)
          }
        }}
        onBlur={(event) => {
          if (event.relatedTarget?.id !== toggleId) setPicker(null)
        }}
        onCompositionStart={() => {
          composing.current = true
        }}
        onCompositionEnd={() => {
          composing.current = false
        }}
        onKeyDown={handleKey}
      />
      <div className="flex flex-wrap items-center gap-1">
        <Button
          type="button"
          variant="ghost"
          size="sm"
          onClick={() => {
            setPicker(picker ? null : 'manual')
            setActive(0)
            input.current?.focus()
          }}
          id={toggleId}
          onBlur={(event) => {
            if (event.relatedTarget !== input.current) setPicker(null)
          }}
          aria-label={t('picker')}
          title={t('picker')}
          aria-haspopup="listbox"
          aria-expanded={picker !== null}
          disabled={sending}
        >
          <AtSignIcon aria-hidden="true" />
        </Button>
        <Button
          type="button"
          variant={humansOnly ? 'secondary' : 'ghost'}
          size="sm"
          aria-pressed={humansOnly}
          disabled={sending}
          onClick={() => {
            if (!humansOnly) setSelected((old) => old.filter((entry) => entry.kind !== 'agent'))
            setFormat('none')
            setHumansOnly(!humansOnly)
            setError(null)
          }}
        >
          <UsersIcon aria-hidden="true" />
          {t('humansOnly')}
        </Button>
        {canSelectFormat && (
          <RoomOutputFormatPicker
            format={format}
            disabled={sending}
            onChange={(next) => {
              setFormat(next)
              setError(null)
            }}
          />
        )}
        <Button
          type="submit"
          className="ml-auto"
          size="sm"
          disabled={!connected || sending || !text.trim() || stale || tooLong}
        >
          <ArrowUpIcon aria-hidden="true" />
          {t(sending ? 'sending' : 'send')}
        </Button>
      </div>
      {warning && (
        <p role="alert" className="text-sm text-destructive">
          {t(warning)}
        </p>
      )}
    </form>
  )
}
