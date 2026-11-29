'use client'

import { useMemo } from 'react'

import { useAgents } from '@/lib/hooks/use-agents'

export interface LinkedSubAgent {
  readonly id: string
  readonly name: string
}

const NONE: ReadonlySet<string> = new Set()

/** The agent's connected subagents by name, from the ids the settings draft holds. */
export function useLinkedSubAgents(ids: ReadonlySet<string> = NONE): readonly LinkedSubAgent[] {
  const { data: agents } = useAgents({ enabled: ids.size > 0 })
  return useMemo(
    () => (agents ?? []).filter((agent) => ids.has(agent.id)).map(({ id, name }) => ({ id, name })),
    [agents, ids],
  )
}
