'use client'

import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { ApiError } from '@/lib/api/client'
import {
  canWriteRoomAnswer,
  pickRoomChoice,
  roomQuestionDecision,
  type RoomAnswerDecision,
} from '@moldy/room-client/room-command'
import type { RoomTimelineItem, RoomWaitAnswer } from '@/lib/ag-ui/room-types'

export type RoomWaitDecision = RoomAnswerDecision

export type RoomAnswerHandler = (
  item: RoomTimelineItem,
  answer: RoomWaitDecision,
  clientRequestId: string,
) => Promise<void>

interface Props {
  item: RoomTimelineItem
  slot: RoomWaitAnswer
  onAnswer: RoomAnswerHandler
  onRefresh: () => void
}

export function RoomWaitAnswerForm({ item, slot, onAnswer, onRefresh }: Props) {
  const t = useTranslations('roomTimeline.answer')
  const choiceName = useId()
  const [text, setText] = useState('')
  const [choices, setChoices] = useState<number[]>([])
  const [action, setAction] = useState<'retry' | 'skip' | 'cancel' | null>(null)
  const [status, setStatus] = useState<
    'idle' | 'sending' | 'accepted' | 'stale' | 'blocked' | 'error'
  >('idle')
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])
  const inFlight = useRef(false)
  const requestId = useRef<string | null>(null)
  const decision: RoomWaitDecision | null =
    slot.kind === 'connection'
      ? action && slot.actions.includes(action)
        ? { kind: 'connection', action, attempt: slot.attempt }
        : null
      : roomQuestionDecision(slot, text, choices)

  function edit() {
    requestId.current = null
    setStatus('idle')
  }

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (!decision || inFlight.current || status === 'accepted' || status === 'stale') return
    inFlight.current = true
    requestId.current ??= crypto.randomUUID()
    setStatus('sending')
    try {
      await onAnswer(item, decision, requestId.current)
      if (!mounted.current) return
      setText('')
      setChoices([])
      setAction(null)
      requestId.current = null
      setStatus('accepted')
    } catch (error) {
      if (!mounted.current) return
      inFlight.current = false
      if (error instanceof ApiError && [401, 403, 404, 409].includes(error.status)) {
        setText('')
        setChoices([])
        setAction(null)
        requestId.current = null
        setStatus('stale')
        onRefresh()
      } else {
        setStatus(error instanceof ApiError && error.status === 422 ? 'blocked' : 'error')
      }
    }
  }
  if (status === 'accepted' || status === 'stale')
    return (
      <p role="status" className="text-sm text-muted-foreground">
        {t(status)}
      </p>
    )

  const legend =
    slot.kind === 'connection' ? t('connection', { attempt: slot.attempt }) : slot.prompt
  return (
    <form
      onSubmit={submit}
      aria-label={legend}
      data-room-wait-id={item.id}
      data-room-answer-kind={slot.kind}
      className="moldy-muted-panel grid gap-3 p-3"
    >
      <fieldset disabled={status === 'sending'} className="grid min-w-0 gap-2">
        <legend className="mb-2 text-sm font-medium whitespace-pre-wrap wrap-anywhere">
          {legend}
        </legend>
        {slot.kind === 'options' && (
          <p className="text-sm text-muted-foreground">
            {t('multiChoices', { min: slot.minSelections, max: slot.maxSelections })}
          </p>
        )}
        {(slot.kind === 'option' || slot.kind === 'options') &&
          slot.options.map((option) => (
            <label key={option.index} className="flex items-start gap-2 text-sm">
              <input
                type={slot.kind === 'options' ? 'checkbox' : 'radio'}
                name={choiceName}
                aria-label={option.label}
                checked={choices.includes(option.index)}
                disabled={
                  slot.kind === 'options' &&
                  choices.length >= slot.maxSelections &&
                  !choices.includes(option.index)
                }
                onChange={() => {
                  edit()
                  setChoices((current) =>
                    pickRoomChoice(current, option.index, slot.kind === 'options'),
                  )
                  setText('')
                }}
              />
              <span className="wrap-anywhere">{option.label}</span>
            </label>
          ))}
        {canWriteRoomAnswer(slot) && (
          <label className="grid gap-1 text-sm">
            {t(slot.kind === 'text' ? 'response' : 'customResponse')}
            <Textarea
              value={text}
              onChange={(event) => {
                edit()
                setText(event.target.value)
                setChoices([])
              }}
            />
          </label>
        )}
        {slot.kind === 'connection' &&
          slot.actions.map((next) => (
            <label key={next} className="flex items-center gap-2 text-sm">
              <input
                type="radio"
                name={choiceName}
                aria-label={t(`actions.${next}`)}
                checked={action === next}
                onChange={() => {
                  edit()
                  setAction(next)
                }}
              />
              {t(`actions.${next}`)}
            </label>
          ))}
      </fieldset>
      {status === 'blocked' || status === 'error' ? (
        <p role="alert" className="text-sm text-destructive">
          {t(status)}
        </p>
      ) : null}
      <Button
        type="submit"
        size="sm"
        className="justify-self-start"
        disabled={!decision || status === 'sending'}
      >
        {t('submit')}
      </Button>
    </form>
  )
}
