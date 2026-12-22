import { useLayoutEffect, useRef, useState } from 'react'
import { ApiError } from '@/lib/api/client'
import { toRespond } from '@/lib/chat/decision-mappers'
import { useHiTL, type HiTLContextValue } from '@/lib/chat/hitl-context'
import { canRespondToAction, useApprovalGeneration } from '@/lib/chat/hitl-readiness'

export interface AvatarProposalArgs {
  phase?: number
  session_id?: string
  agent_name?: string | null
  card_id?: string
  appearance?: unknown
  reason?: string | null
  hitl_interrupt_id?: string
  hitl_action_index?: number
}

export type AvatarChoice = 'confirm' | 'another' | 'skip'
export type AvatarProblem = 'stale' | 'invalid' | 'failed'

function problemOf(error: unknown): AvatarProblem {
  if (error instanceof DOMException && error.name === 'InvalidStateError') return 'stale'
  if (error instanceof ApiError && error.status === 409) return 'stale'
  if (error instanceof ApiError && error.status === 422) return 'invalid'
  return 'failed'
}

function open(hitl: HiTLContextValue | null, target: AvatarProposalArgs) {
  return hitl !== null && canRespondToAction(hitl, target)
}

export function useAvatarDecision(target: AvatarProposalArgs) {
  const hitl = useHiTL()
  const generation = useApprovalGeneration(hitl)
  const ready = open(hitl, target)
  const turn = JSON.stringify([target.hitl_interrupt_id, target.hitl_action_index, generation])
  const latest = useRef({ hitl, target, turn })
  const [answered, setAnswered] = useState<string | null>(null)
  useLayoutEffect(() => {
    latest.current = { hitl, target, turn }
  })

  const canAnswer = () => open(latest.current.hitl, latest.current.target)

  async function answer(
    payload: Record<string, unknown> & { choice: AvatarChoice },
    display: string,
  ): Promise<AvatarProblem | null> {
    const now = latest.current
    if (!now.hitl || !canAnswer()) return 'failed'
    const decision = toRespond(JSON.stringify(payload))
    const { hitl_action_index: index, hitl_interrupt_id: id } = now.target
    setAnswered(now.turn)
    try {
      if (now.hitl.registerDecision && id && index !== undefined)
        await now.hitl.registerDecision(index, decision, display, id)
      else await now.hitl.onResumeDecisions([decision], display)
      return null
    } catch (error) {
      setAnswered(null)
      return problemOf(error)
    }
  }

  const askedAgain = ready && answered !== turn
  return { ready, waiting: answered !== null && !askedAgain, canAnswer, answer }
}
