'use client'

import { useEffect, useRef } from 'react'
import { useAui, useAuiState } from '@assistant-ui/react'

import { reportClientWarning } from '@/lib/logging/client-logger'
import type { MessagesEnvelope } from '@/lib/types'
import type { SkillBuilderSession } from '@/lib/types/skill-builder'

export function resolveAutoFirstMessage(
  session: Pick<SkillBuilderSession, 'status' | 'user_request'> | undefined,
  envelope: MessagesEnvelope | undefined,
): string | null {
  if (!session || session.status !== 'active') return null
  if (!envelope) return null
  if ((envelope.messages?.length ?? 0) > 0) return null
  if (envelope.active_run || envelope.latest_run) return null
  const text = session.user_request?.trim()
  return text ? text : null
}

export function SkillBuilderAutoRequest({ text }: { readonly text: string | null }) {
  const aui = useAui()
  const isThreadEmpty = useAuiState((s) => s.thread?.isEmpty ?? false)
  const sentRef = useRef(false)

  useEffect(() => {
    if (!text || sentRef.current || !isThreadEmpty) return
    sentRef.current = true
    try {
      aui.thread.append({
        content: [{ type: 'text', text }],
        runConfig: { custom: { initialSkillBuilderRequest: true } },
      })
    } catch (err) {
      reportClientWarning('skill-builder', 'auto first message append error:', err)
    }
  }, [aui, isThreadEmpty, text])

  return null
}
