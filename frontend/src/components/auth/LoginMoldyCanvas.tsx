'use client'

import { useEffect, useRef } from 'react'
import type { GazeTarget, MoldyCharacter, MoldyStage } from '@moldy/moldy-character'

export type LoginMoldyPose = 'idle' | 'email' | 'typing' | 'covered' | 'revealed'
export type LoginMoldyGaze = GazeTarget | null
export type LoginMoldyReaction = { kind: 'failure' | 'success'; count: number } | null

const LOGIN_ID = 'moldy-login'
const LOGIN_APPEARANCE = {
  tint: '#97e1ca',
  shape: 'normal',
  top: 'sprout',
  head: 'none',
  face: 'none',
  neck: 'none',
  hand: 'none',
} as const
const GAZE_GAIN = 1.25

type ProbedWindow = Window & { __moldyLoginProbe?: (character: MoldyCharacter) => void }

function eyeTarget(gaze: LoginMoldyGaze): GazeTarget | null {
  if (!gaze || !Number.isFinite(gaze.x) || !Number.isFinite(gaze.y)) return null
  const clamp = (value: number) => Math.max(-1, Math.min(1, value)) || 0
  return { x: clamp(GAZE_GAIN * gaze.x), y: clamp(-GAZE_GAIN * gaze.y), source: gaze.source }
}

export function LoginMoldyCanvas({
  pose,
  gaze,
  reaction,
  onState,
}: {
  pose: LoginMoldyPose
  gaze: LoginMoldyGaze
  reaction: LoginMoldyReaction
  onState: (state: 'ready' | 'off') => void
}) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const character = useRef<MoldyCharacter | null>(null)
  const report = useRef(onState)
  const latest = useRef({ pose, gaze })
  const shown = useRef<{ reaction: LoginMoldyReaction }>({ reaction })
  const finished = useRef(false)

  useEffect(() => {
    report.current = onState
  }, [onState])

  useEffect(() => {
    const element = canvas.current
    if (!element) return
    let stage: MoldyStage | null = null
    let frame = 0
    let closed = false
    const close = (notify: boolean) => {
      if (closed) return
      closed = true
      character.current = null
      window.cancelAnimationFrame(frame)
      stage?.dispose()
      stage = null
      if (notify) report.current('off')
    }
    const fail = () => close(true)
    import('@moldy/moldy-character')
      .then(({ createStage }) => {
        if (closed) return
        stage = createStage('login', element, { onContextLoss: (lost) => lost && fail() })
        const moldy = stage.show(LOGIN_ID, LOGIN_APPEARANCE)
        frame = window.requestAnimationFrame(() => {
          if (closed) return
          character.current = moldy
          void moldy.play('wave')
          apply(moldy, latest.current.pose, latest.current.gaze)
          report.current('ready')
          ;(window as ProbedWindow).__moldyLoginProbe?.(moldy)
        })
      })
      .catch(fail)
    window.addEventListener('pagehide', fail, { once: true })
    return () => {
      window.removeEventListener('pagehide', fail)
      close(false)
    }
  }, [])

  useEffect(() => {
    latest.current = { pose, gaze }
    const moldy = character.current
    if (!moldy || finished.current) return
    apply(moldy, pose, gaze)
    if (pose === 'typing' && gaze?.source === 'caret') moldy.typingImpulse()
  }, [pose, gaze])

  useEffect(() => {
    const moldy = character.current
    if (!moldy || !reaction || reaction === shown.current.reaction || finished.current) return
    shown.current.reaction = reaction
    moldy.react(reaction.kind)
    if (reaction.kind === 'success') {
      finished.current = true
      canvas.current?.animate?.([{ scale: '1' }, { scale: '.9' }], {
        duration: 190,
        easing: 'ease-out',
        fill: 'forwards',
      })
    }
  }, [reaction])

  return <canvas ref={canvas} aria-hidden className="auth-login-renderer-canvas" />
}

function apply(moldy: MoldyCharacter, pose: LoginMoldyPose, gaze: LoginMoldyGaze) {
  moldy.setEyesCovered(pose === 'covered' || pose === 'revealed', pose === 'revealed')
  moldy.setGaze(eyeTarget(gaze))
  if (pose === 'idle') moldy.cancelTyping()
}
