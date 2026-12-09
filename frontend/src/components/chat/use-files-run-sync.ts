'use client'

import { useEffect, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useAuiState } from '@assistant-ui/react'
import { conversationKeys } from '@/lib/hooks/use-conversations'

export function useInvalidateFilesOnRunComplete(conversationId: string | null): void {
  const queryClient = useQueryClient()
  const isRunning = useAuiState((s) => s.thread.isRunning)
  const prevRunning = useRef(isRunning)

  useEffect(() => {
    const wasRunning = prevRunning.current
    prevRunning.current = isRunning
    if (!wasRunning || isRunning || !conversationId) return

    const invalidate = () =>
      void queryClient.invalidateQueries({
        queryKey: conversationKeys.files(conversationId),
      })
    invalidate()
    const timer = setTimeout(invalidate, 2000)
    return () => clearTimeout(timer)
  }, [isRunning, conversationId, queryClient])
}
