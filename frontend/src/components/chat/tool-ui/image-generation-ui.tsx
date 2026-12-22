'use client'

import { useLayoutEffect, useRef, useState } from 'react'
import type { ToolCallMessagePartProps } from '@assistant-ui/react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { toRespond } from '@/lib/chat/decision-mappers'
import { useHiTL, type HiTLContextValue } from '@/lib/chat/hitl-context'
import { canRespondToAction, useApprovalGeneration } from '@/lib/chat/hitl-readiness'
import { MintActionButton } from './builder-form-controls'

interface ImageDecisionTarget {
  phase: number
  hitl_interrupt_id?: string
  hitl_action_index?: number
}

type ImageToolProps = ToolCallMessagePartProps<ImageDecisionTarget, unknown>

function useImageDecisionKey({ toolCallId, args }: ImageToolProps) {
  const hitl = useHiTL()
  const generation = useApprovalGeneration(hitl)
  return hitl?.canRespond !== undefined || hitl?.canRespondTo
    ? JSON.stringify([toolCallId, args.hitl_interrupt_id, args.hitl_action_index, generation])
    : toolCallId
}

function LegacyImageAction({
  target,
  complete,
  choice,
}: {
  target: ImageDecisionTarget
  complete: boolean
  choice: 'generate' | 'regenerate'
}) {
  const hitl = useHiTL()
  const t = useTranslations('chat.avatarProposal')
  const label = t('chooseAgain')
  const [submitted, setSubmitted] = useState(false)
  const sending = useRef(false)
  const activeContext = useRef<HiTLContextValue | null>(null)
  const ready = !complete && !!hitl && canRespondToAction(hitl, target)

  useLayoutEffect(() => {
    activeContext.current = ready ? hitl : null
    return () => {
      activeContext.current = null
    }
  }, [hitl, ready])

  async function submit() {
    if (
      !hitl ||
      !ready ||
      activeContext.current !== hitl ||
      sending.current ||
      !canRespondToAction(hitl, target)
    )
      return
    const decision = toRespond(JSON.stringify({ choice }))
    let send: () => Promise<void>
    if (hitl.canRespond !== undefined || hitl.canRespondTo) {
      const { registerDecision } = hitl
      const { hitl_action_index: index, hitl_interrupt_id: id } = target
      if (!registerDecision || index === undefined || !id) return
      send = () => registerDecision(index, decision, label, id)
    } else {
      send = () => hitl.onResumeDecisions([decision], label)
    }
    sending.current = true
    setSubmitted(true)
    try {
      await send()
    } catch {
      sending.current = false
      setSubmitted(false)
      if (activeContext.current === hitl) toast.error(t('failed'))
    }
  }

  if (complete || submitted) return null
  return (
    <div className="my-3">
      <MintActionButton onClick={() => void submit()} disabled={!ready} label={label} />
    </div>
  )
}

export function ImageChoiceToolUI(props: ImageToolProps) {
  return (
    <LegacyImageAction
      key={useImageDecisionKey(props)}
      target={props.args}
      complete={props.status.type === 'complete'}
      choice="generate"
    />
  )
}

export function ImageApprovalToolUI(props: ImageToolProps) {
  return (
    <LegacyImageAction
      key={useImageDecisionKey(props)}
      target={props.args}
      complete={props.status.type === 'complete'}
      choice="regenerate"
    />
  )
}
