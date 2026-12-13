'use client'
import { createContext, useContext } from 'react'
import type { ConversationWithAgent } from '@/lib/types'

export const CompletedChats = createContext<readonly ConversationWithAgent[]>([])
export const useCompletedChats = () => useContext(CompletedChats)

export function completedChats(pages: readonly ConversationWithAgent[][]) {
  const latest = new Map<string, ConversationWithAgent>()
  for (const page of pages)
    for (const row of page) {
      if (
        row.unread_count > 0 &&
        row.last_activity_source === 'user' &&
        row.last_unread_at &&
        row.agent_id &&
        row.agent?.id === row.agent_id
      )
        latest.set(row.id, row)
    }
  return [...latest.values()]
}
