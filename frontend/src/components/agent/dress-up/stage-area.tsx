'use client'
import dressUp from './dress-up.module.css'

import { useEffect, useRef, type KeyboardEvent, type PointerEvent } from 'react'
import { useTranslations } from 'next-intl'
import type { Appearance } from '@moldy/moldy-character/appearance'
import type { DressUpStage } from '@moldy/moldy-character/dress-up'
import type { DressUpManner } from '@/lib/agents/dress-up/history'
import type { DressUpPart } from '@/lib/agents/dress-up/outfit'
import type { TintShades } from '@/lib/agents/dress-up/tint'
import { MoldyStage } from './stage'

const TURN_PER_PX = 0.011
const CLICK_SLOP_PX = 5
const REST_MS = 80
const SHORT_STAGE_PX = 480
const FRAMING = {
  inset: (height: number) =>
    height < SHORT_STAGE_PX ? { top: 40, bottom: 10 } : { top: 64, bottom: 72 },
}

interface Drag {
  x: number
  y: number
  at: number
  speed: number
  moved: number
}

interface StageAreaProps {
  agentId: string
  look: Appearance
  manner: DressUpManner
  view: DressUpPart
  shades: TintShades
  available: boolean
  stage: DressUpStage | null
  onStage: (stage: DressUpStage | null) => void
  onUnavailable: () => void
}

export function StageArea({
  agentId,
  look,
  manner,
  view,
  shades,
  available,
  stage,
  onStage,
  onUnavailable,
}: StageAreaProps) {
  const t = useTranslations('agent.dressUp')
  const host = useRef<HTMLButtonElement>(null)
  const drag = useRef<Drag | null>(null)
  const turned = useRef(false)

  useEffect(() => {
    if (!stage) return
    const follow = (event: globalThis.PointerEvent) => {
      const box = host.current?.getBoundingClientRect()
      if (!box || drag.current || event.pointerType === 'touch') return
      const x = (event.clientX - box.left - box.width / 2) / (window.innerWidth * 0.3)
      const y = (box.top + box.height * 0.48 - event.clientY) / (window.innerHeight * 0.4)
      stage.gaze(Math.max(-1, Math.min(1, x)), Math.max(-1, Math.min(1, y)))
    }
    window.addEventListener('pointermove', follow, { passive: true })
    return () => window.removeEventListener('pointermove', follow)
  }, [stage])

  function grab(event: PointerEvent<HTMLButtonElement>) {
    if (event.button !== 0) return
    event.currentTarget.setPointerCapture(event.pointerId)
    drag.current = { x: event.clientX, y: event.clientY, at: event.timeStamp, speed: 0, moved: 0 }
    turned.current = false
  }
  function pull(event: PointerEvent<HTMLButtonElement>) {
    const from = drag.current
    if (!from) return
    const across = event.clientX - from.x
    const seconds = Math.max(1, event.timeStamp - from.at) / 1000
    from.speed = from.speed * 0.6 + ((across * TURN_PER_PX) / seconds) * 0.4
    from.moved += Math.hypot(across, event.clientY - from.y)
    Object.assign(from, { x: event.clientX, y: event.clientY, at: event.timeStamp })
    if (from.moved <= CLICK_SLOP_PX) return
    turned.current = true
    stage?.turn(across * TURN_PER_PX)
  }
  function drop(event: PointerEvent<HTMLButtonElement>) {
    const from = drag.current
    drag.current = null
    if (from && turned.current) stage?.release(event.timeStamp - from.at > REST_MS ? 0 : from.speed)
  }
  function steer(event: KeyboardEvent) {
    if (event.key === 'ArrowLeft') stage?.nudge(-1)
    else if (event.key === 'ArrowRight') stage?.nudge(1)
    else if (event.key === 'Home') stage?.face()
    else return
    event.preventDefault()
  }

  if (!available)
    return (
      <p role="status" className={dressUp.unavailable}>
        {t('unavailable')}
      </p>
    )
  return (
    <button
      ref={host}
      type="button"
      className={dressUp.stageButton}
      aria-label={t('stage')}
      onPointerDown={grab}
      onPointerMove={pull}
      onPointerUp={drop}
      onPointerCancel={() => {
        drag.current = null
        turned.current = false
        stage?.release()
      }}
      onClick={() => {
        if (!turned.current) stage?.poke()
        turned.current = false
      }}
      onDoubleClick={() => stage?.face()}
      onKeyDown={steer}
    >
      <MoldyStage
        agentId={agentId}
        look={look}
        manner={manner}
        view={view}
        shades={shades}
        entrance="greet"
        framing={FRAMING}
        onStage={onStage}
        onUnavailable={onUnavailable}
      />
    </button>
  )
}
