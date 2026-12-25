'use client'

import { createContext, useContext, type ReactNode } from 'react'

import { agentCan } from '@/lib/authz/permissions'
import type { Agent, AgentBrief, McpToolBrief, SkillBrief, ToolBrief } from '@/lib/types'

export function withLinked<Row extends { id: string }, Linked extends { id: string }>(
  rows: readonly Row[],
  linked: readonly Linked[],
): (Row | Linked)[] {
  const listed = new Set(rows.map((row) => row.id))
  return [...rows, ...linked.filter((link) => !listed.has(link.id))]
}

export interface AgentAccess {
  canEdit: boolean
  canShare: boolean
  canDeploy: boolean
  canDelete: boolean
  canRun: boolean
  ownerOnly: ReadonlySet<string>
  ownerKeyModelId: string | null
  links: AgentLinks
}

export interface AgentLinks {
  tools: readonly ToolBrief[]
  mcpTools: readonly McpToolBrief[]
  skills: readonly SkillBrief[]
  subAgents: readonly AgentBrief[]
  sharedIds: ReadonlySet<string>
  hiddenCount: number
}

type AccessSource = {
  my_permissions?: readonly string[] | null
  view?: string
  owner_only_settings?: readonly string[]
  owner_model_connected?: boolean
} & Partial<
  Pick<
    Agent,
    'model' | 'tools' | 'mcp_tools' | 'skills' | 'sub_agents' | 'shared_link_ids' | 'hidden_links'
  >
>

const FULL_ACCESS: AgentAccess = {
  canEdit: true,
  canShare: true,
  canDeploy: true,
  canDelete: true,
  canRun: true,
  ownerOnly: new Set(),
  ownerKeyModelId: null,
  links: linksOf(null),
}

const AgentAccessContext = createContext<AgentAccess>(FULL_ACCESS)

function linksOf(agent: AccessSource | null | undefined): AgentLinks {
  return {
    tools: agent?.tools ?? [],
    mcpTools: agent?.mcp_tools ?? [],
    skills: agent?.skills ?? [],
    subAgents: agent?.sub_agents ?? [],
    sharedIds: new Set(agent?.shared_link_ids),
    hiddenCount: Object.values(agent?.hidden_links ?? {}).reduce((sum, n) => sum + n, 0),
  }
}

export function agentAccessOf(agent: AccessSource | null | undefined): AgentAccess {
  return {
    canEdit: agentCan(agent, 'can_edit'),
    canShare: agentCan(agent, 'can_share'),
    canDeploy: agentCan(agent, 'can_deploy'),
    canDelete: agentCan(agent, 'can_delete'),
    canRun: agentCan(agent, 'can_run'),
    ownerOnly: new Set(agent?.owner_only_settings),
    ownerKeyModelId: agent?.owner_model_connected ? (agent.model?.id ?? null) : null,
    links: linksOf(agent),
  }
}

export function AgentAccessProvider({
  access,
  children,
}: {
  access: AgentAccess
  children: ReactNode
}) {
  return <AgentAccessContext.Provider value={access}>{children}</AgentAccessContext.Provider>
}

export function useAgentAccess(): AgentAccess {
  return useContext(AgentAccessContext)
}
