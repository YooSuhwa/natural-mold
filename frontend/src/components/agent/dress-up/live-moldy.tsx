'use client'
import lookCard from './look-card.module.css'

import { useLayoutEffect, useRef, useState } from 'react'
import { UserRoundIcon } from 'lucide-react'
import type { Appearance } from '@moldy/moldy-character/appearance'
import { shadeVariables } from './css-variables'
import { MoldyStage } from './stage'
import { useTintShades } from './use-tint-shades'
import { useVisible } from './use-visible'

const FRAMING = { zoom: 1.02, lift: 0.02 }

interface LiveMoldyProps {
  agentId: string
  look: Appearance
  entrance: 'greet' | 'arrive'
  available: boolean
  paused: boolean
  onUnavailable: () => void
}

export function LiveMoldy({
  agentId,
  look,
  entrance,
  available,
  paused,
  onUnavailable,
}: LiveMoldyProps) {
  const host = useRef<HTMLSpanElement>(null)
  const visible = useVisible(host)
  const [seen, setSeen] = useState(visible)
  if (visible && !seen) setSeen(true)
  const shades = useTintShades(look.tint)
  useLayoutEffect(() => shadeVariables(shades)(host.current), [shades])
  return (
    <span ref={host} className={lookCard.stage}>
      {!available ? (
        <UserRoundIcon className="size-8" aria-hidden />
      ) : seen ? (
        <MoldyStage
          agentId={agentId}
          look={look}
          shades={shades}
          entrance={entrance}
          framing={FRAMING}
          paused={paused || !visible}
          onUnavailable={onUnavailable}
        />
      ) : null}
    </span>
  )
}
