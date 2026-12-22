'use client'
import dressUp from './dress-up.module.css'

import { useEffect, useRef, useState } from 'react'
import type { Appearance } from '@moldy/moldy-character/appearance'
import type { DressUpOptions, DressUpStage } from '@moldy/moldy-character/dress-up'
import type { DressUpManner } from '@/lib/agents/dress-up/history'
import type { DressUpPart } from '@/lib/agents/dress-up/outfit'
import type { TintShades } from '@/lib/agents/dress-up/tint'

const RECOVERY_LIMIT_MS = 3_000

interface MoldyStageProps {
  agentId: string
  look: Appearance
  shades: TintShades
  entrance: 'greet' | 'arrive'
  framing: Omit<DressUpOptions, 'onContextLoss'>
  manner?: DressUpManner
  view?: DressUpPart
  paused?: boolean
  onStage?: (stage: DressUpStage | null) => void
  onUnavailable: () => void
}

export function MoldyStage({
  agentId,
  look,
  shades,
  entrance,
  framing,
  manner = 'pick',
  view = 'shape',
  paused = false,
  onStage,
  onUnavailable,
}: MoldyStageProps) {
  const host = useRef<HTMLSpanElement>(null)
  const [stage, setStage] = useState<DressUpStage | null>(null)
  const latest = useRef({ look, entrance, framing, onStage, onUnavailable })
  useEffect(() => {
    latest.current = { look, entrance, framing, onStage, onUnavailable }
  })

  useEffect(() => {
    const canvas = document.createElement('canvas')
    host.current?.append(canvas)
    let made: DressUpStage | null = null
    let gone = false
    let recovery: ReturnType<typeof setTimeout> | undefined
    const fail = () => {
      if (!gone) latest.current.onUnavailable()
    }
    void import('@moldy/moldy-character/dress-up')
      .then(({ createDressUpStage }) => {
        if (gone) return
        const start = latest.current
        made = createDressUpStage(canvas, agentId, start.look, {
          ...start.framing,
          onContextLoss: (lost) => {
            clearTimeout(recovery)
            if (lost) recovery = setTimeout(fail, RECOVERY_LIMIT_MS)
          },
        })
        if (start.entrance === 'arrive') made.arrive(start.look)
        else made.greet()
        setStage(made)
        start.onStage?.(made)
      })
      .catch(fail)
    return () => {
      gone = true
      clearTimeout(recovery)
      if (made) latest.current.onStage?.(null)
      setStage(null)
      made?.dispose()
      canvas.remove()
    }
  }, [agentId])

  const { disc, side, shade } = shades
  useEffect(() => stage?.paintGround({ disc, side, shade }), [stage, disc, side, shade])
  useEffect(() => stage?.aim(view), [stage, view])
  useEffect(() => stage?.show(look, manner === 'swirl' ? 'swirl' : 'wear'), [stage, look, manner])
  useEffect(() => stage?.pause(paused), [stage, paused])

  return (
    <span ref={host} className={dressUp.canvas} data-ready={stage ? '' : undefined} aria-hidden />
  )
}
