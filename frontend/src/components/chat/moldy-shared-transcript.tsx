'use client'

import { useMemo, type ReactNode } from 'react'
import dynamic from 'next/dynamic'
import { useTranslations } from 'next-intl'

import { AgentAvatar } from '@/components/agent/agent-avatar'
import { InboxMessageNote } from '@/components/chat/inbox-message-note'
import { CollapsiblePill } from '@/components/chat/tool-ui/collapsible-pill'
import { parseInboxMessage } from '@/lib/chat/inbox-message'
import { extractChips, type ChipInfo } from '@/lib/share/extract-chips'
import type { Message } from '@/lib/types'
import type { SharedConversationView, TurnTrace } from '@/lib/types/share'

export type MoldyPublicTranscript = Pick<SharedConversationView, 'messages' | 'agent' | 'traces'>

const SharedMarkdownContent = dynamic(
  () => import('@/components/chat/markdown-content').then((m) => m.MarkdownContent),
  {
    ssr: false,
    loading: () => <div className="h-16 animate-pulse rounded-md bg-muted" aria-hidden />,
  },
)

export function MoldySharedTranscript({ messages, agent, traces }: MoldyPublicTranscript) {
  const t = useTranslations('sharedConversation')
  // 라이브 채팅 UX와 동일하게: 연속된 assistant 메시지는 한 그룹으로 묶고
  // 그룹의 첫 메시지에 chips를 붙인다 ("도우미"가 같은 turn에서 여러 번
  // 말하더라도 헤더는 한 번만, 도구 칩도 그 위에 한 번만).
  const turnGroups = useMemo(() => groupMessagesIntoTurns(messages, traces), [messages, traces])

  return (
    <section className="py-10 sm:py-14">
      <DividerLabel>{t('history')}</DividerLabel>
      <ol className="mt-10 flex flex-col gap-8" data-slot="moldy-shared-transcript">
        {turnGroups.map((group, i) =>
          group.kind === 'user' ? (
            <UserMessageItem key={group.message.id} message={group.message} />
          ) : (
            <AssistantTurnItem
              key={group.messages[0]?.id ?? `turn-${i}`}
              messages={group.messages}
              chips={group.chips}
              agent={agent}
            />
          ),
        )}
      </ol>
    </section>
  )
}

/** 한 turn = (user message) | (assistant 메시지 그룹 + 그 turn의 chips). */
type TurnGroup =
  | { kind: 'user'; message: Message }
  | { kind: 'assistant'; messages: Message[]; chips: ChipInfo[] }

export function isVisibleInPublic(message: Message): boolean {
  if (message.role === 'tool') return false
  return (
    message.role !== 'assistant' ||
    (typeof message.content === 'string' && Boolean(message.content.trim()))
  )
}

function groupMessagesIntoTurns(messages: Message[], traces: TurnTrace[]): TurnGroup[] {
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
    if (!visible.length) return

    // A tool-only message can own the trace from before an approval. Keep
    // those links when rendering the visible reply from the resumed run.
    const matching = new Set<number>()
    for (const message of turn) {
      for (const trace of tracesByMessage.get(message.id) ?? []) {
        if (!usedTraces.has(trace)) matching.add(trace)
      }
    }
    const linked = [...matching].sort((left, right) => left - right)
    for (const index of linked) usedTraces.add(index)
    const legacy = !linked.length ? legacyTraces[nextLegacyTrace++] : undefined
    const chips = legacy
      ? extractChips(legacy)
      : linked.flatMap((index) => extractChips(traces[index]))
    groups.push({ kind: 'assistant', messages: visible, chips })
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
      <span className="select-none moldy-ui-micro moldy-ui-eyebrow font-semibold text-muted-foreground">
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
  agent,
}: {
  messages: Message[]
  chips: ChipInfo[]
  agent: SharedConversationView['agent']
}) {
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
      </div>
    </li>
  )
}
