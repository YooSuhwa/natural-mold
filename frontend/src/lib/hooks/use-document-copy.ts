'use client'

import { useEffect, useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { copyDocumentSource } from '@/lib/api/document-source'
import type { ArtifactSummary } from '@/lib/types'

export function useDocumentCopy(artifact: ArtifactSummary, upload: boolean) {
  const t = useTranslations('chat.rightRail.artifacts')
  const pending = useRef<AbortController | null>(null)
  const clear = useRef<ReturnType<typeof setTimeout> | null>(null)
  const key = JSON.stringify([upload, artifact.id, artifact.version_id, artifact.sha256])
  const [copying, setCopying] = useState<string>()
  const [copied, setCopied] = useState<string>()

  useEffect(
    () => () => {
      pending.current?.abort()
      if (clear.current) clearTimeout(clear.current)
    },
    [key],
  )

  async function copy() {
    pending.current?.abort()
    const controller = new AbortController()
    pending.current = controller
    setCopying(key)
    try {
      await copyDocumentSource(artifact, upload, controller.signal)
      if (controller.signal.aborted) return
      toast.success(t('copied'))
      setCopied(key)
      if (clear.current) clearTimeout(clear.current)
      clear.current = setTimeout(() => setCopied(undefined), 1800)
    } catch {
      if (!controller.signal.aborted) toast.error(t('copyFailed'))
    } finally {
      if (pending.current === controller) {
        pending.current = null
        setCopying(undefined)
      }
    }
  }

  return { copy, copying: copying === key, copied: copied === key }
}
