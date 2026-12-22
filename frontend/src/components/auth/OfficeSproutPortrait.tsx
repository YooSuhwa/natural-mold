'use client'

import Image from 'next/image'
import { useEffect, useRef, useState } from 'react'
import {
  LOGIN_POSE_IMAGES,
  LOGIN_POSE_SIZE,
  loginLookImage,
  type LoginPoseImage,
} from '@moldy/moldy-character/login-poses'

import type { PointerGaze, PointerTarget } from './login-pointer-gaze'
import styles from './OfficeSproutPortrait.module.css'

export type SproutPose =
  | { mode: 'idle' | 'covered' | 'revealed' }
  | { mode: 'email'; x: number; y: number; typing?: boolean }

export const TYPING_HOLD_MS = 400
const CARET_PRIORITY_MS = 3000
const POINTER_IDLE_MS = 3000
export const LOOK_COLUMN_EDGE = 0.08
export const LOOK_ROW_EDGE = 0.2

function normalized(value: number) {
  return Number.isFinite(value) ? Math.min(1, Math.max(-1, value)) : 0
}

function side(value: number, edge: number) {
  const v = normalized(value)
  return v < -edge ? -1 : v > edge ? 1 : 0
}

function lookImage(x: number, y: number) {
  return loginLookImage(side(x, LOOK_COLUMN_EDGE), -side(y, LOOK_ROW_EDGE))
}

export function poseImage(
  pose: SproutPose,
  typing: boolean,
  pointer: PointerTarget,
): LoginPoseImage {
  if (pose.mode === 'covered' || pose.mode === 'revealed') return pose.mode
  if (pose.mode === 'email' && typing) return 'typing'
  if (pointer) return lookImage(pointer.x, pointer.y)
  if (pose.mode === 'email') return lookImage(pose.x, pose.y)
  return 'idle'
}

export function OfficeSproutPortrait({
  pose,
  pointer,
}: {
  pose: SproutPose
  pointer?: PointerGaze
}) {
  const [seenPose, setSeenPose] = useState(pose)
  const [typingPose, setTypingPose] = useState<SproutPose | null>(
    pose.mode === 'email' && pose.typing ? pose : null,
  )
  const [pointed, setPointed] = useState<PointerTarget>(null)
  const caretAt = useRef(-Infinity)
  if (pose !== seenPose) {
    setSeenPose(pose)
    if (pose.mode === 'email') setPointed(null)
    setTypingPose(pose.mode === 'email' && pose.typing ? pose : null)
  }

  useEffect(() => {
    if (pose.mode === 'email') caretAt.current = performance.now()
  }, [pose])

  useEffect(() => {
    if (!typingPose) return
    const timer = window.setTimeout(() => setTypingPose(null), TYPING_HOLD_MS)
    return () => window.clearTimeout(timer)
  }, [typingPose])

  useEffect(() => {
    if (!pointer) return
    const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)')
    let idle = 0
    let stop: (() => void) | null = null
    const follow = () => {
      if (reduce?.matches) {
        stop?.()
        stop = null
        window.clearTimeout(idle)
        setPointed(null)
        return
      }
      stop ??= pointer.subscribe((target) => {
        if (performance.now() - caretAt.current < CARET_PRIORITY_MS) return
        window.clearTimeout(idle)
        setPointed(target)
        if (target) idle = window.setTimeout(() => setPointed(null), POINTER_IDLE_MS)
      })
    }
    follow()
    reduce?.addEventListener?.('change', follow)
    return () => {
      reduce?.removeEventListener?.('change', follow)
      window.clearTimeout(idle)
      stop?.()
    }
  }, [pointer])

  const x = pose.mode === 'email' ? normalized(pose.x) : 0
  const y = pose.mode === 'email' ? normalized(pose.y) : 0
  const shown = poseImage(pose, typingPose === pose, pointed)

  return (
    <div
      className={styles.portrait}
      data-office-sprout=""
      data-pose={pose.mode}
      data-gaze-x={x}
      data-gaze-y={y}
      data-image={shown}
    >
      {LOGIN_POSE_IMAGES.map((name) => (
        <Image
          key={name}
          src={`/moldy-login/${name}.webp`}
          alt=""
          width={LOGIN_POSE_SIZE}
          height={LOGIN_POSE_SIZE}
          className={styles.pose}
          data-pose-image={name}
          data-shown={name === shown || undefined}
          draggable={false}
          loading="eager"
          unoptimized
        />
      ))}
    </div>
  )
}
