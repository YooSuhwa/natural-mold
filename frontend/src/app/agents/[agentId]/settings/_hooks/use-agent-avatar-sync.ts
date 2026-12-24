'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { defaultAppearance, type AppearanceRecord } from '@moldy/moldy-character/appearance'
import { ApiError } from '@/lib/api/client'
import {
  captureAvatar,
  captureTimedOut,
  loadCaptureVersion,
  supportsWebGL,
} from '@/lib/agents/avatar-capture'
import {
  autoRecaptureSuspended,
  clearRecaptureTimeouts,
  recordRecaptureTimeout,
} from '@/lib/agents/avatar-recapture-guard'
import { useSaveAgentAvatar } from '@/lib/hooks/use-agents'
import type { Agent } from '@/lib/types'
import { sameAgentSettings } from '../_lib/agent-settings-draft'

export type AvatarSyncBusy = 'capturing' | 'uploading' | null
export type AvatarSyncNotice =
  | 'pending'
  | 'timeout'
  | 'stopped'
  | 'noWebgl'
  | 'kept'
  | 'synced'
  | null
export type AvatarSyncOutcome = 'uploaded' | 'kept' | 'conflict' | 'pending' | 'timeout' | 'skipped'

type AgentImage = Pick<
  Agent,
  'image_url' | 'image_source' | 'image_appearance_version' | 'image_capture_version'
>

export function protectedAgentImage(agent: AgentImage): boolean {
  if (agent.image_source === 'generated') return true
  return !agent.image_source && !!agent.image_url
}

export function avatarRecaptureNeeded(
  agent: AgentImage,
  record: Pick<AppearanceRecord, 'version'>,
  captureVersion: number,
): boolean {
  if (agent.image_source === 'generated') return false
  if (!agent.image_url) return true
  return (
    agent.image_source === '3d' &&
    (agent.image_appearance_version !== record.version ||
      (agent.image_capture_version ?? 0) < captureVersion)
  )
}

interface SyncOptions {
  imageEtag?: string
  replaceGenerated?: boolean
  lookSaved?: boolean
}

export function useAgentAvatarSync(
  agentId: string,
  agent: AgentImage | undefined,
  record: AppearanceRecord | undefined,
) {
  const saveAvatar = useSaveAgentAvatar(agentId, sameAgentSettings)
  const upload = saveAvatar.mutateAsync
  const [busy, setBusy] = useState<AvatarSyncBusy>(null)
  const [notice, setNotice] = useState<AvatarSyncNotice>(null)
  const [webgl, setWebgl] = useState<boolean | null>(null)
  const [captureVersion, setCaptureVersion] = useState<number | null>(null)
  const [autoPaused, setAutoPaused] = useState(false)
  const running = useRef<Promise<AvatarSyncOutcome> | null>(null)
  const entered = useRef<string | null>(null)

  const takePhoto = useCallback(
    async (saved: AppearanceRecord, options: SyncOptions): Promise<AvatarSyncOutcome> => {
      if (!supportsWebGL()) {
        setNotice('noWebgl')
        return 'skipped'
      }
      const imageEtag = options.imageEtag ?? saved.image_etag
      if (!imageEtag) {
        setNotice('pending')
        return 'skipped'
      }
      setBusy('capturing')
      setNotice(null)
      try {
        let captured: Awaited<ReturnType<typeof captureAvatar>>
        try {
          captured = await captureAvatar(agentId, saved.appearance ?? defaultAppearance(agentId))
        } catch (error) {
          if (!captureTimedOut(error)) {
            setNotice('pending')
            return 'pending'
          }
          setNotice(options.lookSaved ? 'timeout' : 'stopped')
          return 'timeout'
        }
        setCaptureVersion(captured.captureVersion)
        setBusy('uploading')
        try {
          await upload({
            image: captured.image,
            appearanceVersion: saved.version,
            captureVersion: captured.captureVersion,
            imageEtag,
            replaceGenerated: options.replaceGenerated,
          })
          clearRecaptureTimeouts(agentId)
          setAutoPaused(false)
          setNotice('synced')
          return 'uploaded'
        } catch (error) {
          if (error instanceof ApiError && error.code === 'GENERATED_IMAGE_KEPT') {
            setNotice('kept')
            return 'kept'
          }
          if (options.replaceGenerated && error instanceof ApiError && error.status === 409) {
            setNotice(null)
            return 'conflict'
          }
          setNotice('pending')
          return 'pending'
        }
      } finally {
        setBusy(null)
      }
    },
    [agentId, upload],
  )

  const sync = useCallback(
    async (saved: AppearanceRecord, options: SyncOptions = {}): Promise<AvatarSyncOutcome> => {
      const before = running.current
      if (before && !options.lookSaved) return 'skipped'
      const shoot = () => takePhoto(saved, options)
      const photo = before ? before.then(shoot, shoot) : shoot()
      running.current = photo
      try {
        return await photo
      } finally {
        if (running.current === photo) running.current = null
      }
    },
    [takePhoto],
  )

  useEffect(() => {
    if (entered.current === agentId || !agent || !record) return
    entered.current = agentId
    void (async () => {
      const available = supportsWebGL()
      setWebgl(available)
      if (!record.can_edit || !available || protectedAgentImage(agent)) return
      const current = await loadCaptureVersion()
      setCaptureVersion(current)
      if (!avatarRecaptureNeeded(agent, record, current)) return
      if (autoRecaptureSuspended(agentId)) {
        setAutoPaused(true)
        return
      }
      const outcome = await sync(record)
      if (outcome === 'skipped') return
      if (outcome !== 'timeout') {
        clearRecaptureTimeouts(agentId)
        return
      }
      recordRecaptureTimeout(agentId)
      if (autoRecaptureSuspended(agentId)) setAutoPaused(true)
    })().catch(() => undefined)
  }, [agent, agentId, record, sync])

  return { busy, notice, webgl, captureVersion, autoPaused, sync }
}
