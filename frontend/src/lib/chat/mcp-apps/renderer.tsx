'use client'

import type { ReactNode } from 'react'
import { McpAppRenderer, McpAppsRemoteHost, useAuiState } from '@assistant-ui/react'
import { GenericToolFallback } from '@/components/chat/tool-ui/generic-tool-ui'
import { connectionRequirementsOf } from '@/lib/chat/connection-requirement'
import { McpAppConnectionFallback } from './connection-fallback'
import { createMcpAppsScopedFetch } from './scoped-fetch'

export interface MoldyMcpAppRendererOptions {
  readonly conversationId: string
  readonly fallback?: ReactNode
}

async function denyBrowserCapability(): Promise<never> {
  throw new Error('MCP App capability is not granted')
}

const refusals = new WeakMap<Error, ReturnType<typeof connectionRequirementsOf>>()

function refusalOf(error: Error) {
  let requirements = refusals.get(error)
  if (!requirements) {
    requirements = connectionRequirementsOf(error)
    refusals.set(error, requirements)
  }
  return requirements
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function McpAppStandardToolFallback() {
  const part = useAuiState((state) => state.part)
  if (part.type !== 'tool-call') return null
  return (
    <GenericToolFallback
      toolCallId={part.toolCallId}
      toolName={part.toolName}
      args={isRecord(part.args) ? part.args : {}}
      result={part.result}
      isError={part.isError}
      status={part.status}
    />
  )
}

export function createMoldyMcpAppRenderer({
  conversationId,
  fallback,
}: MoldyMcpAppRendererOptions) {
  const resolvedFallback = fallback ?? <McpAppStandardToolFallback />
  return McpAppRenderer({
    host: McpAppsRemoteHost({
      url: `/api/mcp-apps/scoped/${encodeURIComponent(conversationId)}`,
      fetch: createMcpAppsScopedFetch(conversationId),
    }),
    hostInfo: { name: 'Moldy', version: '1' },
    hostContext: { displayMode: 'inline', availableDisplayModes: ['inline'] },
    sandbox: { sandbox: [], product: 'moldy-mcp-app' },
    maxHeight: 800,
    fallback: resolvedFallback,
    loadingFallback: resolvedFallback,
    errorFallback: (error: Error) => (
      <McpAppConnectionFallback requirements={refusalOf(error)}>
        {resolvedFallback}
      </McpAppConnectionFallback>
    ),
    forPart: () => ({
      handlers: {
        openLink: denyBrowserCapability,
        sendMessage: denyBrowserCapability,
      },
    }),
  })
}
