import type { ReactNode } from 'react'
import { NextIntlClientProvider } from 'next-intl'
import { getMessages, getTimeZone } from 'next-intl/server'

type Messages = Record<string, unknown>

export const ROOT_MESSAGE_NAMESPACES = [
  // The retained assistant side chat is mounted by AppLayout, outside the
  // agent route provider, and renders the same thread/tool surfaces.
  'agent',
  'chat',
  'model',
  'skill',
  'usage',
  'appSettings',
  'auth',
  'common',
  // ExportDialog is reachable from the chat navigator (root layout shell), like
  // ShareDialog — so its messages live at the root, outside the chat page scope.
  'conversationExport',
  'metadata',
  'nav',
  // The S25 bell sits in the sidebar utility footer on every screen (plan 13.8).
  'notifications',
  // S21 readiness badge/panel and the S23 per-user connection dialog open from agent
  // cards, the chat screen and the in-chat auth card (plan 13.1).
  'readiness',
  'roomsList',
  // `share` lives at the root because the ShareDialog is only reachable from the
  // global chat navigator (in the root layout shell), which is outside the chat
  // page's own message scope — see chat-navigator / use-conversation-row-actions.
  'share',
  // ResourceShareDialog opens from cards and detail screens of every resource
  // family (agents, skills, tools, MCP, credentials, marketplace) — plan 13.1.
  'sharing',
  'sidebar',
  // Approval modes show wherever a tool is set up or asked about: the chat approval card
  // (also in the root side chat), tool, MCP server and skill screens, company settings.
  'toolApproval',
] as const

export type MessageNamespace = string

export function pickMessageNamespaces(
  messages: Messages,
  namespaces: readonly MessageNamespace[],
): Messages {
  const picked: Messages = {}

  for (const namespace of namespaces) {
    const value = messages[namespace]
    if (value !== undefined) {
      picked[namespace] = value
    }
  }

  return picked
}

export async function getScopedMessages(
  namespaces: readonly MessageNamespace[],
): Promise<Messages> {
  const messages = await getMessages()
  return pickMessageNamespaces(messages, namespaces)
}

export async function ScopedIntlProvider({
  children,
  namespaces,
}: {
  children: ReactNode
  namespaces: readonly MessageNamespace[]
}) {
  const scopedNamespaces = Array.from(new Set([...ROOT_MESSAGE_NAMESPACES, ...namespaces]))
  const [messages, timeZone] = await Promise.all([
    getScopedMessages(scopedNamespaces),
    getTimeZone(),
  ])

  return (
    <NextIntlClientProvider messages={messages} timeZone={timeZone}>
      {children}
    </NextIntlClientProvider>
  )
}
