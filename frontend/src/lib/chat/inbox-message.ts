/**
 * Input an agent put into the conversation. The server stores it as a user-role message
 * whose text starts with a fixed English label (`backend/app/conversation_runs/labels.py`);
 * the sender's own text inside the tags is HTML-escaped, so a `<` after the body starts
 * can only be the closing tag.
 */
// AG-UI reserves names for the two placements in its root user-message channel.
export function isInboxAuthor(name: unknown): boolean {
  return name === 'moldy_inbox' || name === 'moldy_inbox_steer'
}

export function isSteerAuthor(name: unknown): boolean {
  return name === 'moldy_steer' || name === 'moldy_inbox_steer'
}

export const AGENT_INBOX_SOURCES = [
  'subagent_result',
  'parent_instruction',
  'conversation_message',
  'conversation_reply',
] as const

export type AgentInboxSource = (typeof AGENT_INBOX_SOURCES)[number]

export interface InboxMessage {
  readonly source: AgentInboxSource
  readonly body: string
  readonly agentName?: string
  readonly status?: string
  readonly taskId?: string
  readonly fromTitle?: string
  readonly fromConversationId?: string
  readonly superseded?: boolean
}

interface Format {
  readonly source: AgentInboxSource
  readonly lead: string
  readonly container: string
  /** Tags that open the sender's text; the container itself when there is none. */
  readonly bodyTags: readonly string[]
}

const FORMATS: readonly Format[] = [
  {
    source: 'subagent_result',
    lead: 'An async subagent task you started has an update.',
    container: 'task-notification',
    bodyTags: ['result', 'details'],
  },
  {
    source: 'parent_instruction',
    lead: 'The agent that started this task sent a follow-up instruction.',
    container: 'parent-instruction',
    bodyTags: [],
  },
  {
    source: 'conversation_message',
    lead: 'Another conversation of the same user sent a request.',
    container: 'conversation-message',
    bodyTags: ['request'],
  },
  {
    source: 'conversation_reply',
    lead: 'A conversation you sent a request to has answered.',
    container: 'conversation-reply',
    bodyTags: ['answer'],
  },
]

const SUPERSEDED = 'This update is from an earlier run of this task'

export function isAgentInboxSource(source: string | null | undefined): source is AgentInboxSource {
  return AGENT_INBOX_SOURCES.some((item) => item === source)
}

function unescape(text: string): string {
  // `&amp;` last: `&amp;lt;` is the sender's literal "&lt;".
  return text.replaceAll('&lt;', '<').replaceAll('&gt;', '>').replaceAll('&amp;', '&')
}

function field(header: string, name: string): string | undefined {
  const open = `<${name}>`
  const start = header.indexOf(open)
  if (start < 0) return undefined
  const from = start + open.length
  const end = header.indexOf(`</${name}>`, from)
  if (end < 0) return undefined
  return unescape(header.slice(from, end)) || undefined
}

/**
 * The agent-sent input in `text`, or `null` when the text is anything else. Cut-off text
 * (a label still streaming, a stored message past its limit) parses with what is there.
 */
export function parseInboxMessage(text: string | null | undefined): InboxMessage | null {
  if (typeof text !== 'string') return null
  for (const format of FORMATS) {
    // The label sentence, the rest of its line, then the container on the next line.
    if (!text.startsWith(`${format.lead} `)) continue
    const lineEnd = text.indexOf('\n')
    const open = `<${format.container}>`
    if (lineEnd < 0 || !text.startsWith(open, lineEnd + 1)) return null
    const inside = text.slice(lineEnd + 1 + open.length)

    let header = ''
    let rest = inside
    if (format.bodyTags.length > 0) {
      const found = format.bodyTags
        .map((tag) => ({ tag, at: inside.indexOf(`<${tag}>`) }))
        .filter((item) => item.at >= 0)
        .sort((a, b) => a.at - b.at)[0]
      header = found ? inside.slice(0, found.at) : inside
      rest = found ? inside.slice(found.at + found.tag.length + 2) : ''
    }
    const bodyEnd = rest.indexOf('<')
    const body = unescape(bodyEnd < 0 ? rest : rest.slice(0, bodyEnd)).trim()
    const closed = text.indexOf(`</${format.container}>`)
    const closing = closed < 0 ? '' : text.slice(closed + open.length + 1).trimStart()

    return {
      source: format.source,
      body,
      agentName: field(header, 'agent-name'),
      status: field(header, 'status'),
      taskId: field(header, 'task-id'),
      fromTitle: field(header, 'from-title'),
      fromConversationId: field(header, 'from-conversation'),
      ...(closing.startsWith(SUPERSEDED) ? { superseded: true } : {}),
    }
  }
  return null
}
