'use client'

import { createContext, useContext, useMemo, type ReactNode } from 'react'
import { useAuiState } from '@assistant-ui/react'
import { useTranslations } from 'next-intl'
import { AgUiSteerMessageContext, wireChatMessageId } from '@/lib/ag-ui/chat-message-identity'
import { useMoldyAgUiActivities } from '@/lib/ag-ui/activity-context'
import { useMainBinding } from '@/lib/ag-ui/main-conversation'
import { EvidenceConversation } from './context/document-evidence'
import { candidateLinks, findAgentLookup, type AgentLink } from './agent-search-data'

export const HasAgentResults = createContext(false)

export function AgentSearchLinks({ links }: { links: readonly AgentLink[] }) {
  const t = useTranslations('moldyHome')
  if (!links.length) return null
  const label = t('agentResults')
  return (
    <div
      role="group"
      aria-label={label}
      className="order-2 flex flex-wrap items-center gap-2 text-sm"
    >
      <span className="text-xs text-muted-foreground">{label}</span>
      {links.map(({ url, name, conversation, title }) => (
        <span
          key={conversation ?? url}
          className="inline-flex min-w-0 flex-wrap items-center gap-x-2"
        >
          <a
            href={url}
            target="_blank"
            rel="noopener noreferrer"
            className="break-all text-primary-strong-text underline underline-offset-2 hover:decoration-2"
          >
            {name}
          </a>
          {conversation && (
            <a
              href={conversation}
              target="_blank"
              rel="noopener noreferrer"
              className="break-all text-xs text-muted-foreground underline underline-offset-2 hover:decoration-2"
            >
              {title ?? t('agentSource', { name })}
            </a>
          )}
        </span>
      ))}
    </div>
  )
}

export function AgentSearchResults({ children }: { children: ReactNode }) {
  const conversation = useContext(EvidenceConversation)
  const binding = useMainBinding(conversation ?? '')
  const steers = useContext(AgUiSteerMessageContext)
  const scope = useMoldyAgUiActivities()
  const wire = useAuiState((s) =>
    binding &&
    conversation &&
    conversation === scope?.conversationId &&
    s.message?.role === 'assistant'
      ? wireChatMessageId(s.message)
      : undefined,
  )
  const restored = wire ? scope?.agentResults?.get(wire) : undefined
  const part = useAuiState((s) =>
    binding && conversation && !restored
      ? findAgentLookup(s.thread.messages, s.message.index, steers)
      : undefined,
  )
  const links = useMemo(() => {
    if (!restored) return part ? candidateLinks(part) : []
    return restored.map(({ agentId, conversationId, name }) => {
      const url = '/agents/' + agentId
      return {
        name,
        url,
        conversation: conversationId ? url + '/conversations/' + conversationId : undefined,
      }
    })
  }, [part, restored])
  return (
    <HasAgentResults value={links.length > 0}>
      {children}
      {links.length > 0 && <AgentSearchLinks links={links} />}
    </HasAgentResults>
  )
}
