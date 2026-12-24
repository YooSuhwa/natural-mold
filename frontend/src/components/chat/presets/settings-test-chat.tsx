'use client'

import { useState } from 'react'
import { Provider as JotaiProvider } from 'jotai'
import { MessageSquareIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { AgUiRuntimeSection } from '@/components/chat/ag-ui-runtime-section'
import { ChatRightRail } from '@/components/chat/right-rail/chat-right-rail'
import { Button } from '@/components/ui/button'
import { useChatHistoryDisplay } from '@/lib/ag-ui/use-chat-history-display'
import { testRequestId } from '@/lib/agents/private-chat-session-storage'
import { useSettingsTestChat } from '@/lib/hooks/use-private-chat'
import { currentOrgScope } from '@/lib/org-scope/org-scope-signal'
import type { Message } from '@/lib/types'

const EMPTY_MESSAGES: Message[] = []
const noop = () => {}

export interface SettingsTestChatOptions {
  readonly active?: boolean
  readonly agentId: string
  readonly agentName?: string
  readonly agentImageUrl?: string | null
  readonly savedVersion?: string
}

export function SettingsTestChat({
  active = true,
  agentId,
  agentName,
  agentImageUrl,
  savedVersion = '',
}: SettingsTestChatOptions) {
  const t = useTranslations('agent.settings')
  const common = useTranslations('common')
  const { generation } = currentOrgScope()
  const [requestId] = useState(() => testRequestId(agentId, savedVersion))
  const session = useSettingsTestChat(generation, agentId, requestId, active)
  if (!active) return null

  return (
    <div className="moldy-card flex h-full min-h-0 flex-col">
      <p className="border-b px-4 py-2 text-xs text-muted-foreground">{t('testWarning')}</p>
      <div className="flex min-h-0 flex-1 flex-col">
        {session.isPending ? (
          <p role="status" className="p-4 text-sm text-muted-foreground">
            {t('testStarting')}
          </p>
        ) : session.isError ? (
          <div role="alert" className="flex items-center gap-2 p-4 text-sm">
            {t('testUnavailable')}
            <Button size="sm" variant="outline" onClick={() => void session.refetch()}>
              {common('retry')}
            </Button>
          </div>
        ) : (
          <JotaiProvider key={`${generation}:${session.data.id}`}>
            <div className="flex min-h-0 flex-1">
              <div className="flex min-w-0 flex-1 flex-col">
                <SettingsTestConversation
                  conversationId={session.data.id}
                  agentId={agentId}
                  agentName={agentName}
                  agentImageUrl={agentImageUrl}
                />
              </div>
              <ChatRightRail conversationId={session.data.id} />
            </div>
          </JotaiProvider>
        )}
      </div>
    </div>
  )
}

function SettingsTestConversation({
  conversationId,
  agentId,
  agentName,
  agentImageUrl,
}: Pick<SettingsTestChatOptions, 'agentId' | 'agentName' | 'agentImageUrl'> & {
  readonly conversationId: string
}) {
  const t = useTranslations('agent.settings')
  const { display, onHistoryDisplay } = useChatHistoryDisplay(conversationId)
  return (
    <AgUiRuntimeSection
      agentId={agentId}
      conversationId={conversationId}
      onHistoryDisplay={onHistoryDisplay}
      onRuntimeStatusChange={noop}
      onStreamEnd={noop}
      serverLatestRun={display?.latest_run ?? null}
      serverMessages={display?.messages ?? EMPTY_MESSAGES}
      threadProps={{
        chatPreset: 'settingsTest',
        conversationId,
        agentImageUrl,
        agentName,
        emptyContent: (
          <div className="flex flex-col items-center justify-center py-8 text-center text-muted-foreground">
            <MessageSquareIcon className="mb-3 size-8 text-primary-strong-text" />
            <p className="text-sm font-medium">{t('tabs.test')}</p>
          </div>
        ),
      }}
    />
  )
}
