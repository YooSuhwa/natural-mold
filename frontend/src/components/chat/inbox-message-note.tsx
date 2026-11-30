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

/** "서브에이전트 결과 · 리서처 · 완료": who sent the input and how it ended. */
export function useInboxMessageHeader() {
  const t = useTranslations('chat.inboxMessage')
  return (message: Omit<InboxMessage, 'body'>): string =>
    [
      t(`source.${message.source}`),
      message.source === 'subagent_result' ? message.agentName : message.fromTitle,
      // The status tag is the sender's text: an unknown one is shown as it came.
      message.status && STATUSES.has(message.status)
        ? t(`status.${message.status}`)
        : message.status,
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

/** An input an agent sent, shown apart from what the user typed. */
export function InboxMessageNote({
  message,
  className,
  fallbackText,
}: {
  readonly fallbackText?: string | null
  readonly message: InboxMessage | null
  readonly className?: string
}) {
  const t = useTranslations('chat.inboxMessage')
  const header = useInboxMessageHeader()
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
        {message?.superseded ? <Badge variant="secondary">{t('superseded')}</Badge> : null}
      </summary>
      <p className="mt-2 max-h-60 overflow-y-auto whitespace-pre-wrap break-words">
        {(message ? message.body : fallbackText) || t('empty')}
      </p>
    </details>
  )
}
