import type { ThreadMessage } from '@assistant-ui/react'
import { z } from 'zod'
import { isSteerBubble } from '@/lib/ag-ui/chat-message-identity'
import { toolCallFailed } from '@/lib/chat/tool-result-status'

export function findAgentLookup(
  messages: readonly ThreadMessage[],
  index: number,
  steers: ReadonlySet<string>,
) {
  const hasText = (message: ThreadMessage) =>
    message.content.some((part) => part.type === 'text' && part.text.trim())
  const answer = messages[index]
  if (answer?.role !== 'assistant' || !hasText(answer)) return
  const run = answer.metadata?.runId
  for (let i = index + 1; i < messages.length; i++) {
    const later = messages[i]
    if (later.role !== 'assistant' || isSteerBubble(later, steers)) break
    if (hasText(later)) return
  }
  for (let i = index; i >= 0; i--) {
    const message = messages[i]
    if (message.role !== 'assistant' || isSteerBubble(message, steers)) break
    if (run && message.metadata?.runId && run !== message.metadata.runId) break
    for (let n = message.content.length - 1; n >= 0; n--) {
      const part = message.content[n]
      if (part.type !== 'tool-call' || part.toolName !== 'moldy_platform_read') continue
      if (part.args?.kind === 'agent' || part.args?.kind === 'conversation') return part
      if (part.args?.kind === 'selected') return
    }
  }
}

const id = '[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}'
const agent = z.string().regex(new RegExp('^/agents/' + id + '$'))
const chat = z.string().regex(new RegExp('^/agents/' + id + '/conversations/' + id + '$'))
const name = z.string().trim().min(1).max(200)
const response = z.object({
  reference_only: z.literal(true),
  unavailable: z.literal(false).optional(),
  explicit: z.literal(false).optional(),
  items: z
    .array(
      z.discriminatedUnion('kind', [
        z.object({
          kind: z.literal('agent'),
          name,
          url: agent,
          matching_conversation: chat.optional(),
        }),
        z.object({
          kind: z.literal('conversation'),
          name,
          url: chat,
          agent_name: name,
          agent_url: agent,
        }),
      ]),
    )
    .max(5),
})

export type AgentLink = {
  name: string
  url: string
  conversation?: string
  title?: string
}

export function candidateLinks(part: NonNullable<ReturnType<typeof findAgentLookup>>): AgentLink[] {
  if (part.isPreliminary || toolCallFailed(part)) return []
  let result: unknown = part.result
  if (typeof result === 'string') {
    if (result.length > 65536) return []
    try {
      result = JSON.parse(result)
    } catch {
      return []
    }
  }
  const parsed = response.safeParse(result)
  if (!parsed.success) return []
  const links = new Map<string, AgentLink>()
  for (const row of parsed.data.items) {
    if (row.kind !== part.args.kind) return []
    const link: AgentLink =
      row.kind === 'agent'
        ? { name: row.name, url: row.url, conversation: row.matching_conversation }
        : { name: row.agent_name, url: row.agent_url, conversation: row.url, title: row.name }
    if (link.conversation && !link.conversation.startsWith(link.url + '/conversations/')) return []
    links.set(link.conversation ?? link.url, link)
  }
  return [...links.values()]
}

export function isAgentPath(href: string | undefined) {
  return Boolean(href && href.startsWith('/agents/') && !/^\/agents\/new(?:[/?#]|$)/.test(href))
}
