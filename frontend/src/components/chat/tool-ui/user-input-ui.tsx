'use client'

import { useState, useCallback, useId, useLayoutEffect, useMemo, useRef } from 'react'
import type { ToolCallMessagePartProps } from '@assistant-ui/react'
import { MessageSquareQuoteIcon, CheckCircle2Icon, SendIcon, Loader2Icon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { cn, toggleSetItem } from '@/lib/utils'
import { toRespond } from '@/lib/chat/decision-mappers'
import { useHiTL } from '@/lib/chat/hitl-context'
import { canRespondToAction, useApprovalGeneration } from '@/lib/chat/hitl-readiness'
import { useApprovalDeadline } from '@/lib/hooks/use-approval-deadline'
import type { UserInputOption, UserInputQuestion } from '@/lib/types'
import { CountdownBadge } from './countdown-badge'
import { QuestionFlowCard } from './question-flow-card'
import { OptionListCard } from './option-list-card'

interface AskUserArgs {
  mode?: 'question_flow' | 'option_list'
  title?: string
  /** 복수 질문 */
  questions?: UserInputQuestion[]
  /** 단일 질문 폴백 */
  question?: string
  type?: UserInputQuestion['type']
  options?: Array<string | UserInputOption>
  minSelections?: number
  maxSelections?: number
  /** 입력 만료 timeout (초) — 미지정 시 5분 */
  timeout_seconds?: number
  /** 입력 식별자 — deadline 리셋 키로 사용 */
  approval_id?: string
  /** 표준 HiTL interrupt 내 action index */
  hitl_action_index?: number
  hitl_total_actions?: number
  hitl_interrupt_id?: string | null
  allowed_decisions?: string[]
}

type Answers = Record<number, unknown>

function SingleSelectInput({
  question,
  selected,
  onSelect,
}: {
  question: UserInputQuestion
  selected: string | null
  onSelect: (value: string) => void
}) {
  return (
    <div className="space-y-2">
      <p className="text-sm font-medium">{question.question}</p>
      <div className="flex flex-wrap gap-2">
        {question.options?.map((opt) => (
          <button
            key={opt.label}
            type="button"
            onClick={() => onSelect(opt.label)}
            className={cn(
              'rounded-full border px-3 py-1.5 text-xs transition-[background-color,border-color,color,box-shadow]',
              selected === opt.label
                ? 'border-primary bg-primary/10 text-primary-foreground ring-1 ring-primary/30'
                : 'border-border hover:border-primary/50 hover:bg-accent',
            )}
          >
            {opt.label}
          </button>
        ))}
      </div>
    </div>
  )
}

function MultiSelectInput({
  question,
  selected,
  onToggle,
}: {
  question: UserInputQuestion
  selected: Set<string>
  onToggle: (value: string) => void
}) {
  return (
    <div className="space-y-2">
      <p className="text-sm font-medium">{question.question}</p>
      <div className="space-y-1.5">
        {question.options?.map((opt) => {
          const checked = selected.has(opt.label)
          return (
            <label
              key={opt.label}
              className={cn(
                'flex cursor-pointer items-center gap-2.5 rounded-lg border px-3 py-2 text-xs transition-[background-color,border-color]',
                checked ? 'border-primary/50 bg-primary/5' : 'border-border hover:bg-accent',
              )}
            >
              <input
                type="checkbox"
                aria-label={opt.label}
                checked={checked}
                onChange={() => onToggle(opt.label)}
                className="size-3.5 rounded border-border accent-primary"
              />
              <span>{opt.label}</span>
              {opt.description && <span className="text-muted-foreground">{opt.description}</span>}
            </label>
          )
        })}
      </div>
    </div>
  )
}

function TextInput({
  question,
  value,
  onChange,
  onFocus,
  placeholder,
}: {
  question: UserInputQuestion
  value: string
  onChange: (value: string) => void
  onFocus: () => void
  placeholder: string
}) {
  return (
    <div className="space-y-2">
      <p className="text-sm font-medium">{question.question}</p>
      <textarea
        aria-label={question.question || question.label || placeholder}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onFocus={onFocus}
        placeholder={placeholder}
        className="w-full resize-none rounded-lg border border-border bg-background px-3 py-2 text-sm outline-hidden transition-colors placeholder:text-muted-foreground focus:border-primary/50 focus:ring-1 focus:ring-primary/30"
        rows={3}
      />
    </div>
  )
}

function formatStructuredResult(value: unknown): string | null {
  if (typeof value !== 'object' || value === null) return null
  const payload = value as {
    mode?: unknown
    labels?: unknown
  }

  if (payload.mode === 'option_list' && Array.isArray(payload.labels)) {
    return payload.labels.map(String).join(', ')
  }

  if (payload.mode === 'question_flow' && typeof payload.labels === 'object' && payload.labels) {
    return Object.values(payload.labels)
      .map((label) => (Array.isArray(label) ? label.map(String).join(', ') : String(label)))
      .filter(Boolean)
      .join(' | ')
  }

  return null
}

export function formatUserInputResult(result: unknown): string {
  if (typeof result === 'string') {
    const trimmed = result.trim()
    if (trimmed.startsWith('{') && trimmed.endsWith('}')) {
      try {
        const parsed = JSON.parse(trimmed) as unknown
        return formatStructuredResult(parsed) ?? result
      } catch {
        return result
      }
    }
    return result
  }
  return formatStructuredResult(result) ?? JSON.stringify(result)
}

function CompletedBadge({ result }: { result: unknown }) {
  const t = useTranslations('chat.userInput')
  const display = formatUserInputResult(result)
  return (
    <div className="moldy-status-surface moldy-status-success moldy-status-card flex items-center gap-2 text-xs">
      <CheckCircle2Icon className="moldy-status-icon size-3.5 shrink-0" />
      <span className="moldy-status-text font-medium">{t('completed')}</span>
      {display && <span className="moldy-status-muted-text truncate">{display}</span>}
    </div>
  )
}

/** string[] → {label}[] 변환. 스트리밍 부분 args에선 배열이 아닐 수 있어
 * Array.isArray로 가드한다 (문자열 조각은 length>0을 통과해 map에서 크래시). */
function normalizeOptions(options?: Array<string | UserInputOption>): UserInputQuestion['options'] {
  if (!Array.isArray(options) || options.length === 0) return undefined
  return options.flatMap((o) =>
    typeof o === 'string' ? [{ label: o }] : o && typeof o.label === 'string' ? [o] : [],
  )
}

/** args에서 질문 배열 정규화 */
function normalizeQuestions(args: AskUserArgs): UserInputQuestion[] {
  if (Array.isArray(args.questions) && args.questions.length > 0) {
    return args.questions
      .filter((q) => q && typeof q === 'object')
      .map((q) => ({
        ...q,
        question: q.question ?? q.label ?? q.id ?? '',
        label: q.label ?? q.question ?? q.id,
        options: normalizeOptions(q.options),
        type: q.type ?? (q.options?.length ? 'single_select' : 'text'),
        required: q.required ?? true,
      }))
  }
  if (args.question) {
    const opts = normalizeOptions(args.options)
    return [
      {
        question: args.question,
        label: args.question,
        // options가 있으면 자동으로 single_select
        type: args.type ?? (opts?.length ? 'single_select' : 'text'),
        options: opts,
        required: true,
      },
    ]
  }
  return []
}

export function UserInputUI(props: ToolCallMessagePartProps<AskUserArgs, unknown>) {
  return <UserInputForm {...props} />
}

type UserInputFormProps = Pick<
  ToolCallMessagePartProps<AskUserArgs, unknown>,
  'args' | 'status' | 'result'
>

export function UserInputForm(props: UserInputFormProps) {
  const hitl = useHiTL()
  const args = props.args
  const generation = useApprovalGeneration(hitl)
  // A replacement interrupt can be rendered in the same tool call. Its answer
  // and local submission state belong to the newly confirmed action slot.
  const action =
    hitl?.canRespond !== undefined
      ? JSON.stringify([
          args?.hitl_interrupt_id,
          args?.hitl_action_index,
          args?.approval_id,
          generation,
        ])
      : undefined
  return <UserInputFormBody key={action} {...props} hitl={hitl} />
}

function UserInputFormBody({
  args,
  result,
  status,
  hitl,
}: UserInputFormProps & { hitl: ReturnType<typeof useHiTL> }) {
  const t = useTranslations('chat.userInput')
  const canRespond =
    canRespondToAction(hitl, args) &&
    (hitl?.canRespond === undefined || status.type === 'requires-action')
  const ready = useRef(canRespond)
  const sending = useRef(false)
  useLayoutEffect(() => {
    ready.current = canRespond
    return () => {
      ready.current = false
    }
  }, [canRespond])
  const [answers, setAnswers] = useState<Answers>({})
  const [submitState, setSubmitState] = useState<'idle' | 'submitting' | 'submitted'>('idle')
  const [submittedDisplay, setSubmittedDisplay] = useState<string | null>(null)
  const [submitError, setSubmitError] = useState(false)

  const questions = useMemo(() => normalizeQuestions(args ?? {}), [args])
  const optionListOptions = useMemo(() => normalizeOptions(args?.options) ?? [], [args?.options])
  const displayTitle = args?.title?.trim() === t('inputRequired') ? undefined : args?.title
  const submitDecision = useCallback(
    async (decision: ReturnType<typeof toRespond>, displayText?: string) => {
      if (typeof args?.hitl_action_index === 'number' && hitl?.registerDecision) {
        await hitl.registerDecision(
          args.hitl_action_index,
          decision,
          displayText,
          args.hitl_interrupt_id,
        )
        return
      }
      await hitl?.onResumeDecisions([decision], displayText)
    },
    [args, hitl],
  )

  const submitResponse = useCallback(
    async (message: string, displayText: string) => {
      if (!ready.current || sending.current) return
      sending.current = true
      setSubmitState('submitting')
      setSubmittedDisplay(displayText)
      setSubmitError(false)
      try {
        await submitDecision(toRespond(message), displayText)
        setSubmitState('submitted')
      } catch {
        sending.current = false
        setSubmittedDisplay(null)
        setSubmitState('idle')
        setSubmitError(true)
      }
    },
    [submitDecision],
  )

  // 입력 인스턴스별 안정 키 — args.approval_id 우선, 없으면 마운트 시 생성
  const fallbackId = useId()
  const approvalId = args?.approval_id ?? `ask-user-${fallbackId}`

  // requires-action 상태일 때만 timer 활성
  const isPending =
    submitState === 'idle' &&
    result === undefined &&
    status.type !== 'complete' &&
    status.type !== 'running'

  const handleSubmit = useCallback(async () => {
    // 응답 직렬화
    const response: Record<string, unknown> = {}
    questions.forEach((q, i) => {
      const key = q.question ?? q.label ?? q.id ?? `question_${i + 1}`
      const val = answers[i]
      if (val instanceof Set) {
        response[key] = Array.from(val)
      } else {
        response[key] = val ?? ''
      }
    })

    // 질문이 1개면 값만 전송, 복수면 객체 전송
    const payload = questions.length === 1 ? Object.values(response)[0] : response

    // 화면 표시용 텍스트
    const displayText = questions
      .map((_, i) => {
        const val = answers[i]
        if (val instanceof Set) return Array.from(val).join(', ')
        return String(val ?? '')
      })
      .join(' | ')

    const message = typeof payload === 'string' ? payload : JSON.stringify(payload)
    await submitResponse(message, displayText)
  }, [answers, questions, submitResponse])

  const expireMessage = t('autoSkipped')
  const handleExpire = useCallback(() => {
    // An AG-UI viewer may have only reopened a conversation. The server owns
    // expiration; a local countdown must never start a run on that user's behalf.
    if (hitl?.canRespond !== undefined || hitl?.canRespondTo || submitState !== 'idle') return
    void submitResponse(expireMessage, expireMessage)
  }, [hitl, submitResponse, submitState, expireMessage])

  const { remaining, isUrgent, formatted, extend } = useApprovalDeadline({
    approvalId: canRespond ? approvalId : '',
    initialTimeoutSeconds: args?.timeout_seconds,
    onExpire: handleExpire,
    active: isPending && canRespond,
  })

  const updateAnswer = useCallback(
    (idx: number, value: unknown) => {
      setAnswers((prev) => ({ ...prev, [idx]: value }))
      extend()
    },
    [extend],
  )

  const toggleMulti = useCallback(
    (idx: number, label: string) => {
      setAnswers((prev) => {
        const current = (prev[idx] as Set<string>) ?? new Set<string>()
        return { ...prev, [idx]: toggleSetItem(current, label) }
      })
      extend()
    },
    [extend],
  )

  // ── 완료 상태 ──
  if (status.type === 'complete' || result !== undefined || submitState === 'submitted') {
    return <CompletedBadge result={submittedDisplay ?? result ?? answers[0]} />
  }

  // ── 로딩 상태 ──
  if (status.type === 'running') {
    return (
      <div className="moldy-chat-card flex items-center gap-2 px-3 py-2 text-xs">
        <Loader2Icon className="size-3.5 animate-spin text-primary-strong" />
        <span className="text-muted-foreground">{t('preparing')}</span>
      </div>
    )
  }

  // ── requires-action: 입력 UI ──
  const allAnswered =
    questions.length > 0 &&
    questions.every((_, i) => {
      const val = answers[i]
      if (val instanceof Set) return val.size > 0
      return val !== undefined && val !== ''
    })

  return (
    <div className="moldy-chat-card moldy-status-warn w-full overflow-hidden border border-border bg-card text-foreground">
      {/* Header */}
      <div className="flex items-center gap-2 border-b border-border/60 px-4 py-3">
        <MessageSquareQuoteIcon className="moldy-status-icon size-4" />
        <span className="text-sm font-medium">{t('inputRequired')}</span>
        {canRespond ? (
          <CountdownBadge
            formatted={formatted}
            isUrgent={isUrgent}
            expired={remaining <= 0}
            label={t('expiresIn')}
            expiredLabel={t('expired')}
            className="ml-auto"
          />
        ) : (
          <span role="status" className="ml-auto text-xs text-muted-foreground">
            {t('preparing')}
          </span>
        )}
      </div>

      <fieldset disabled={!canRespond} className="min-w-0 p-4">
        {submitError && (
          <p role="alert" className="mb-3 text-xs text-destructive">
            {t('resumeFailed')}
          </p>
        )}

        {/* Questions */}
        {args?.mode === 'question_flow' || questions.length > 1 ? (
          <QuestionFlowCard
            id={approvalId}
            title={displayTitle}
            questions={questions}
            submitting={submitState === 'submitting'}
            onInteract={extend}
            onSubmit={(response) => submitResponse(response.message, response.displayText)}
          />
        ) : args?.mode === 'option_list' ? (
          <OptionListCard
            id={approvalId}
            title={displayTitle}
            question={args.question}
            options={optionListOptions}
            minSelections={args.minSelections}
            maxSelections={args.maxSelections}
            submitting={submitState === 'submitting'}
            onInteract={extend}
            onSubmit={(response) => submitResponse(response.message, response.displayText)}
          />
        ) : (
          <>
            <div className="space-y-4">
              {questions.map((q, i) => {
                switch (q.type) {
                  case 'single_select':
                    return (
                      <SingleSelectInput
                        key={i}
                        question={q}
                        selected={(answers[i] as string) ?? null}
                        onSelect={(v) => {
                          updateAnswer(i, v)
                        }}
                      />
                    )
                  case 'multi_select':
                    return (
                      <MultiSelectInput
                        key={i}
                        question={q}
                        selected={(answers[i] as Set<string>) ?? new Set<string>()}
                        onToggle={(v) => toggleMulti(i, v)}
                      />
                    )
                  case 'text':
                  default:
                    return (
                      <TextInput
                        key={i}
                        question={q}
                        value={(answers[i] as string) ?? ''}
                        onChange={(v) => updateAnswer(i, v)}
                        onFocus={extend}
                        placeholder={t('placeholder')}
                      />
                    )
                }
              })}
            </div>

            {/* Submit */}
            <div className="mt-4 flex justify-end">
              <button
                type="button"
                onClick={() => handleSubmit()}
                disabled={!allAnswered || submitState === 'submitting'}
                className={cn(
                  'flex items-center gap-1.5 rounded-full px-4 py-2 text-xs font-medium transition-[background-color,color,opacity]',
                  allAnswered && submitState === 'idle'
                    ? 'bg-primary text-primary-foreground hover:bg-primary/90'
                    : 'cursor-not-allowed bg-muted text-muted-foreground',
                )}
              >
                {submitState === 'submitting' ? (
                  <>
                    <Loader2Icon className="size-3 animate-spin" />
                    {t('sending')}
                  </>
                ) : (
                  <>
                    <SendIcon className="size-3" />
                    {t('confirm')}
                  </>
                )}
              </button>
            </div>
          </>
        )}
      </fieldset>
    </div>
  )
}
