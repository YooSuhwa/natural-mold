'use client'

import { useMemo, type ReactNode } from 'react'
import dynamic from 'next/dynamic'
import { useTranslations } from 'next-intl'
import { AiAnswerNotice } from './ai-answer-notice'

import { AgentAvatar } from '@/components/agent/agent-avatar'
import { InboxMessageNote } from '@/components/chat/inbox-message-note'
import { CollapsiblePill } from '@/components/chat/tool-ui/collapsible-pill'
import { parseInboxMessage } from '@/lib/chat/inbox-message'
import { stoppedForConnection } from '@/lib/share/connection-stop'
import { extractChips, type ChipInfo } from '@/lib/share/extract-chips'
import type { Message } from '@/lib/types'
import type { SharedConversationView, TurnTrace } from '@/lib/types/share'

export type MoldyPublicTranscript = Pick<
  SharedConversationView,
  'messages' | 'agent' | 'traces' | 'connection_stop_notice' | 'connection_stopped'
>

const SharedMarkdownContent = dynamic(
  () => import('@/components/chat/markdown-content').then((m) => m.MarkdownContent),
  {
    ssr: false,
    loading: () => <div className="h-16 animate-pulse rounded-md bg-muted" aria-hidden />,
  },
)

export function MoldySharedTranscript({
  messages,
  agent,
  traces,
  connection_stop_notice: connectionStops = false,
  connection_stopped: requestStopped = false,
}: MoldyPublicTranscript) {
  const t = useTranslations('sharedConversation')
  const status = useTranslations('chat.connection.status')
  const turnGroups = useMemo(
    () => groupMessagesIntoTurns(messages, traces, connectionStops),
    [messages, traces, connectionStops],
  )
  const last = turnGroups.at(-1)
  const trailingStop =
    connectionStops && requestStopped && !(last?.kind === 'assistant' && last.stopped)

  return (
    <section className="py-10 sm:py-14">
      <DividerLabel>{t('history')}</DividerLabel>
      <AiAnswerNotice />
      <ol className="mt-10 flex flex-col gap-8" data-slot="moldy-shared-transcript">
        {turnGroups.map((group, i) =>
          group.kind === 'user' ? (
            <UserMessageItem key={group.message.id} message={group.message} />
          ) : (
            <AssistantTurnItem
              key={group.messages[0]?.id ?? `turn-${i}`}
              messages={group.messages}
              chips={group.chips}
              stopped={group.stopped}
              agent={agent}
            />
          ),
        )}
        {trailingStop && (
          <li className="text-center text-sm text-muted-foreground break-keep">
            {status('sharedRecord')}
          </li>
        )}
      </ol>
    </section>
  )
}

type TurnGroup =
  | { kind: 'user'; message: Message }
  | { kind: 'assistant'; messages: Message[]; chips: ChipInfo[]; stopped: boolean }

export function isVisibleInPublic(message: Message): boolean {
  if (message.role === 'tool') return false
  return (
    message.role !== 'assistant' ||
    (typeof message.content === 'string' && Boolean(message.content.trim()))
  )
}

function groupMessagesIntoTurns(
  messages: Message[],
  traces: TurnTrace[],
  connectionStops: boolean,
): TurnGroup[] {
  const groups: TurnGroup[] = []
  const tracesByMessage = new Map<string, number[]>()
  const legacyTraces: TurnTrace[] = []
  traces.forEach((trace, index) => {
    if (!trace.linked_message_ids?.length) legacyTraces.push(trace)
    for (const id of trace.linked_message_ids ?? []) {
      const linked = tracesByMessage.get(id)
      if (linked) linked.push(index)
      else tracesByMessage.set(id, [index])
    }
  })
  const usedTraces = new Set<number>()
  let nextLegacyTrace = 0
  let pending: Message[] = []

  function addAssistantTurn() {
    const turn = pending
    pending = []
    const visible = turn.filter(isVisibleInPublic)
    const matching = new Set<number>()
    for (const message of turn) {
      for (const trace of tracesByMessage.get(message.id) ?? []) {
        if (!usedTraces.has(trace)) matching.add(trace)
      }
    }
    const linked = [...matching].sort((left, right) => left - right)
    const last = linked.at(-1)
    const stopped = connectionStops && last !== undefined && stoppedForConnection(traces[last])
    if (!visible.length && !stopped) return

    for (const index of linked) usedTraces.add(index)
    const legacy = !linked.length ? legacyTraces[nextLegacyTrace++] : undefined
    const chips = legacy
      ? extractChips(legacy)
      : linked.flatMap((index) => extractChips(traces[index]))
    groups.push({ kind: 'assistant', messages: visible, chips, stopped })
  }

  for (const message of messages) {
    if (message.role === 'user') {
      addAssistantTurn()
      groups.push({ kind: 'user', message })
    }
    if (message.role === 'assistant') pending.push(message)
  }
  addAssistantTurn()
  return groups
}

function DividerLabel({ children }: { children: ReactNode }) {
  return (
    <div className="flex items-center gap-3">
      <span className="h-px flex-1 bg-gradient-to-r from-transparent via-border to-transparent" />
      <span className="select-none text-xs font-medium font-semibold text-muted-foreground">
        {children}
      </span>
      <span className="h-px flex-1 bg-gradient-to-r from-transparent via-border to-transparent" />
    </div>
  )
}

function UserMessageItem({ message }: { message: Message }) {
  const t = useTranslations('chat.runSteer')
  if (message.is_inbox_input) {
    return (
      <li className="flex">
        <InboxMessageNote
          message={parseInboxMessage(message.content)}
          fallbackText={message.content}
        />
      </li>
    )
  }
  return (
    <li className="flex justify-end">
      <div className="moldy-chat-card max-w-17/20 px-4 py-3 text-sm text-foreground">
        {message.is_steer && (
          <span className="text-xs text-muted-foreground">{t('bubbleLabel')}</span>
        )}
        <p className="whitespace-pre-wrap break-words leading-relaxed">{message.content}</p>
      </div>
    </li>
  )
}

function AssistantTurnItem({
  messages,
  chips,
  stopped,
  agent,
}: {
  messages: Message[]
  chips: ChipInfo[]
  stopped: boolean
  agent: SharedConversationView['agent']
}) {
  const t = useTranslations('chat.connection.status')
  return (
    <li className="space-y-3">
      <div className="flex items-center gap-2">
        <AgentAvatar imageUrl={agent.image_url} name={agent.name} size="xs" />
        <span className="text-sm font-semibold text-foreground">{agent.name}</span>
      </div>
      <div className="pl-8 space-y-3">
        {chips.length > 0 && (
          <div className="flex flex-col gap-1.5">
            {chips.map((chip, i) => (
              <CollapsiblePill
                key={i}
                kind={chip.kind}
                status={chip.status}
                title={chip.title}
                meta={chip.meta}
              />
            ))}
          </div>
        )}
        {messages.map((m) => (
          <SharedMarkdownContent key={m.id} content={m.content} />
        ))}
        {stopped && <p className="text-sm text-muted-foreground">{t('sharedRecord')}</p>}
      </div>
    </li>
  )
}
