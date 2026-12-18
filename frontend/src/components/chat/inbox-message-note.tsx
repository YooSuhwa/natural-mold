import { useContext } from 'react'
import { AssistantThreadDynamicContext } from './assistant-thread-context'
import { VerifiedConversationTitle } from '@/components/shared/conversation-recipient'
import { BotIcon, CornerDownRightIcon, MessagesSquareIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { Badge } from '@/components/ui/badge'
import type { AgentInboxSource, InboxMessage } from '@/lib/chat/inbox-message'
import { cn } from '@/lib/utils'

const STATUSES = new Set(['success', 'error', 'timeout', 'cancelled', 'waiting'])
const ICONS = {
  subagent_result: BotIcon,
  parent_instruction: CornerDownRightIcon,
  conversation_message: MessagesSquareIcon,
  conversation_reply: MessagesSquareIcon,
} as const

export function useInboxMessageHeader() {
  const t = useTranslations('chat.inboxMessage')
  return (message: Omit<InboxMessage, 'body'>): string =>
    [
      t(`source.${message.source}`),
      message.source === 'subagent_result' ? message.agentName : undefined,
      message.status && STATUSES.has(message.status) ? t(`status.${message.status}`) : undefined,
    ]
      .filter(Boolean)
      .join(' · ')
}

export function InboxSourceBadge({ source }: { readonly source: AgentInboxSource }) {
  const t = useTranslations('chat.inboxMessage')
  return (
    <Badge variant="outline" data-moldy-inbox-source={source}>
      {t(`source.${source}`)}
    </Badge>
  )
}

export function InboxMessageNote({
  message,
  className,
  fallbackText,
  showOrigin = true,
}: {
  readonly showOrigin?: boolean
  readonly fallbackText?: string | null
  readonly message: InboxMessage | null
  readonly className?: string
}) {
  const t = useTranslations('chat.inboxMessage')
  const header = useInboxMessageHeader()
  const context = useContext(AssistantThreadDynamicContext)
  const other =
    message?.source === 'conversation_message' || message?.source === 'conversation_reply'
  const privateThread = Boolean(context?.user?.id && !context.readOnlyConversation)
  const Icon = message ? ICONS[message.source] : BotIcon
  return (
    <details
      className={cn(
        'w-full max-w-lg rounded-lg border border-dashed border-border bg-background px-3 py-2 text-sm',
        className,
      )}
      data-moldy-inbox-message={message?.source ?? 'agent'}
    >
      <summary className="flex cursor-pointer flex-wrap items-center gap-2 text-muted-foreground">
        <Icon className="size-3.5 shrink-0" aria-hidden />
        <span className="min-w-0 break-words">{message ? header(message) : t('agentInput')}</span>
        {showOrigin && privateThread && other && (
          <VerifiedConversationTitle id={message?.fromConversationId} />
        )}
        {message?.superseded ? <Badge variant="secondary">{t('superseded')}</Badge> : null}
      </summary>
      <p className="mt-2 max-h-60 overflow-y-auto whitespace-pre-wrap break-words">
        {(message ? message.body : fallbackText) || t('empty')}
      </p>
    </details>
  )
}
