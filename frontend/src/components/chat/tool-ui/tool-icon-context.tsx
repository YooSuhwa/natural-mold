'use client'

import { createContext, useContext, type ReactNode } from 'react'
import { PlugIcon, WrenchIcon, type LucideIcon } from 'lucide-react'
import { builtinToolIcon } from '@/lib/chat/tool-icons'
import { getDomainIcon } from '@/components/shared/icon'

const ToolIconIdContext = createContext<Readonly<Record<string, string>>>({})
const McpToolServerContext = createContext<Readonly<Record<string, string>>>({})

export function ToolIconProvider({
  iconIds,
  mcpServers = {},
  children,
}: {
  iconIds: Readonly<Record<string, string>>
  mcpServers?: Readonly<Record<string, string>>
  children: ReactNode
}) {
  return (
    <ToolIconIdContext.Provider value={iconIds}>
      <McpToolServerContext.Provider value={mcpServers}>{children}</McpToolServerContext.Provider>
    </ToolIconIdContext.Provider>
  )
}

export function useToolIcon(toolName: string): LucideIcon {
  const iconIds = useContext(ToolIconIdContext)
  const mcpServers = useContext(McpToolServerContext)
  const builtin = builtinToolIcon(toolName)
  if (builtin) return builtin
  const iconId = iconIds[toolName]
  if (iconId) return getDomainIcon(iconId)
  if (toolName in mcpServers) return PlugIcon
  return WrenchIcon
}

export function useMcpToolServer(toolName: string): string | null {
  const mcpServers = useContext(McpToolServerContext)
  return mcpServers[toolName] ?? null
}
