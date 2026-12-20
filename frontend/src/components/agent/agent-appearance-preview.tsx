'use client'

import { useEffect, useRef, useState } from 'react'
import type { MoldyStage } from '@moldy/moldy-character'
import type { Appearance, Expression } from '@moldy/moldy-character/appearance'

interface AgentAppearancePreviewProps {
  agentId: string
  appearance: Appearance
  expression: Expression
  label: string
  unavailableLabel: string
}

export function AgentAppearancePreview({
  agentId,
  appearance,
  expression,
  label,
  unavailableLabel,
}: AgentAppearancePreviewProps) {
  const host = useRef<HTMLDivElement>(null)
  const stage = useRef<MoldyStage | null>(null)
  const latest = useRef({ appearance, expression })
  const [state, setState] = useState<'loading' | 'ready' | 'off'>('loading')

  useEffect(() => {
    latest.current = { appearance, expression }
    stage.current?.setAppearance(appearance)
    stage.current?.setExpression(expression)
  }, [appearance, expression])

  useEffect(() => {
    const element = host.current
    if (!element) return
    const canvas = document.createElement('canvas')
    canvas.className = 'agent-appearance-canvas'
    element.append(canvas)
    let closed = false
    let created: MoldyStage | null = null
    import('@moldy/moldy-character')
      .then(({ createStage }) => {
        if (closed) return
        created = createStage('editor', canvas, {
          turntable: false,
          onContextLoss: (lost) => setState(lost ? 'off' : 'ready'),
        })
        created.show(agentId, latest.current.appearance)
        created.setExpression(latest.current.expression)
        stage.current = created
        setState('ready')
      })
      .catch(() => {
        if (!closed) setState('off')
      })
    return () => {
      closed = true
      stage.current = null
      created?.dispose()
      canvas.remove()
    }
  }, [agentId])

  return (
    <div className="agent-appearance-stage" data-renderer={state}>
      <div ref={host} role="img" aria-label={label} aria-hidden={state === 'off'} />
      {state === 'off' ? (
        <p role="status" className="px-4 text-center text-xs text-muted-foreground">
          {unavailableLabel}
        </p>
      ) : null}
    </div>
  )
}
