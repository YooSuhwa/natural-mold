'use client'

import { SparklesIcon, XIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { MoldyChat } from '@/components/chat/moldy-chat'
import type { AssistantPanelKind } from '@/lib/hooks/use-private-chat'

interface AssistantPanelProps {
  agentId: string
  agentName: string
  showHeader?: boolean
  createMode?: boolean
  onCreateModeFirstMessage?: (msg: string) => Promise<void>
  initialMessage?: string
  onClose?: () => void
  panel?: AssistantPanelKind
  active?: boolean
}

export function AssistantPanel(props: AssistantPanelProps) {
  const { agentId, agentName, createMode, showHeader = true, onClose } = props
  const t = useTranslations('agent.assistant')
  const tc = useTranslations('common')

  return (
    <div className="moldy-card flex h-full min-h-0 flex-col">
      {showHeader && (
        <div className="flex items-center gap-2 border-b px-4 py-3">
          <SparklesIcon className="size-4 text-primary-strong-text" />
          <h3 className="text-sm font-semibold">{t('title')}</h3>
          <span className="text-xs text-muted-foreground">
            {t('description', { agentName: agentName || ' ' })}
          </span>
          {onClose ? (
            <button
              type="button"
              className="ml-auto inline-flex size-7 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
              onClick={onClose}
              aria-label={tc('close')}
            >
              <XIcon className="size-4" />
            </button>
          ) : null}
        </div>
      )}
      <div className="flex min-h-0 flex-1 flex-col">
        {agentId ? (
          <MoldyChat
            preset="settingsAssistant"
            createMode={createMode}
            agentId={agentId}
            agentName={agentName}
            panel={props.panel ?? 'settings'}
            active={props.active ?? true}
            initialMessage={props.initialMessage}
          />
        ) : props.onCreateModeFirstMessage ? (
          <MoldyChat
            preset="pendingAgent"
            agentName={agentName}
            onFirstMessage={props.onCreateModeFirstMessage}
          />
        ) : null}
      </div>
    </div>
  )
}
