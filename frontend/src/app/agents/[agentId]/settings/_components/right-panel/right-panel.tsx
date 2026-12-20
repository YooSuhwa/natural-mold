'use client'

import { useTranslations } from 'next-intl'
import {
  WrenchIcon,
  MessageSquareIcon,
  HelpCircleIcon,
  ClockIcon,
  SettingsIcon,
  KeyRoundIcon,
} from 'lucide-react'
import { Tabs, TabsContent } from '@/components/ui/tabs'
import { LineTabsList, LineTabsTrigger } from '@/components/ui/line-tabs'
import { AssistantPanel } from '@/components/agent/assistant-panel'
import { useAgentAccess } from '@/components/agent/agent-access-context'
import type { AgentIdentityMode, RuntimePolicyV1 } from '@/lib/types'
import { TriggersTab } from '../triggers-tab'
import { TestChatPanel } from './test-chat-panel'
import { OpenerEditor } from './opener-editor'
import type { AgentAppearanceImage } from './agent-appearance-panel'
import { SettingsPanel } from './settings-panel'
import { ApiPanel } from './api-panel'

export type RightTab = 'fix' | 'test' | 'opener' | 'schedule' | 'settings' | 'api'

interface RightPanelProps {
  tab: RightTab
  onTabChange: (tab: RightTab) => void
  agentId: string
  agentName: string
  agentImageUrl: string | null
  agentImage?: AgentAppearanceImage
  savedAgentVersion?: string
  identityMode?: AgentIdentityMode
  onIdentityModeChange?: (mode: AgentIdentityMode) => void
  runtimePolicy?: RuntimePolicyV1 | null
  onRuntimePolicyChange?: (value: RuntimePolicyV1 | null) => void
  modelContextWindow?: number | null
  subAgentIds?: ReadonlySet<string>
  openerQuestions: string[]
  onOpenerQuestionsChange: (q: string[]) => void
  onRequestDeleteTrigger: (target: { id: string; description: string }) => void
  createMode?: boolean
  onCreateModeFirstMessage?: (msg: string) => Promise<void>
  initialFixMessage?: string
}

export function RightPanel({
  tab,
  onTabChange,
  agentId,
  agentName,
  agentImageUrl,
  agentImage,
  savedAgentVersion,
  identityMode,
  onIdentityModeChange,
  runtimePolicy,
  onRuntimePolicyChange,
  modelContextWindow,
  subAgentIds,
  openerQuestions,
  onOpenerQuestionsChange,
  onRequestDeleteTrigger,
  createMode = false,
  onCreateModeFirstMessage,
  initialFixMessage,
}: RightPanelProps) {
  const t = useTranslations('agent.settings')
  const { canEdit, canDeploy, canRun } = useAgentAccess()

  return (
    <Tabs
      value={tab}
      onValueChange={(v) => onTabChange(v as RightTab)}
      className="flex min-h-0 flex-1 flex-col"
    >
      <div className="@container sticky top-0 z-10 bg-background">
        <LineTabsList className="w-full flex-wrap group-data-horizontal/tabs:h-auto [&>button]:min-h-11 [&>button]:flex-auto [&>button]:px-2 [&_svg]:hidden @2xl:[&_svg]:block">
          {canEdit ? (
            <LineTabsTrigger value="fix">
              <WrenchIcon className="size-3.5" />
              {t('tabs.fix')}
            </LineTabsTrigger>
          ) : null}
          {canEdit && canRun ? (
            <LineTabsTrigger value="test">
              <MessageSquareIcon className="size-3.5" />
              {t('tabs.test')}
            </LineTabsTrigger>
          ) : null}
          <LineTabsTrigger value="opener">
            <HelpCircleIcon className="size-3.5" />
            {t('tabs.opener')}
          </LineTabsTrigger>
          <LineTabsTrigger value="schedule">
            <ClockIcon className="size-3.5" />
            {t('tabs.schedule')}
          </LineTabsTrigger>
          <LineTabsTrigger value="settings">
            <SettingsIcon className="size-3.5" />
            {t('tabs.settings')}
          </LineTabsTrigger>
          {canDeploy ? (
            <LineTabsTrigger value="api">
              <KeyRoundIcon className="size-3.5" />
              {t('tabs.api')}
            </LineTabsTrigger>
          ) : null}
        </LineTabsList>
      </div>

      <p className="px-4 pt-2 text-xs text-muted-foreground">{t(`tabHelp.${tab}`)}</p>
      <TabsContent
        value="fix"
        keepMounted
        className="flex flex-1 min-h-0 flex-col overflow-hidden p-4 data-[state=inactive]:hidden"
      >
        {canEdit ? (
          <AssistantPanel
            agentId={agentId}
            agentName={agentName}
            showHeader={false}
            active={tab === 'fix'}
            createMode={createMode}
            onCreateModeFirstMessage={onCreateModeFirstMessage}
            initialMessage={initialFixMessage}
          />
        ) : null}
      </TabsContent>

      <TabsContent
        value="test"
        keepMounted
        className="flex flex-1 min-h-0 flex-col overflow-hidden p-4 data-[state=inactive]:hidden"
      >
        {!agentId ? (
          <CreateModePlaceholder label={t('createModeLocked')} />
        ) : canEdit && canRun ? (
          <TestChatPanel
            key={`${agentId}:${savedAgentVersion ?? ''}`}
            active={tab === 'test'}
            agentId={agentId}
            agentName={agentName}
            agentImageUrl={agentImageUrl}
            savedVersion={savedAgentVersion}
          />
        ) : null}
      </TabsContent>

      <TabsContent
        value="opener"
        keepMounted
        className="flex-1 overflow-auto p-4 data-[state=inactive]:hidden"
      >
        <fieldset disabled={!canEdit}>
          <OpenerEditor questions={openerQuestions} onChange={onOpenerQuestionsChange} />
        </fieldset>
      </TabsContent>

      <TabsContent
        value="schedule"
        keepMounted
        className="flex-1 overflow-auto p-4 data-[state=inactive]:hidden"
      >
        {!agentId ? (
          <CreateModePlaceholder label={t('createModeLocked')} />
        ) : (
          <TriggersTab agentId={agentId} onRequestDelete={onRequestDeleteTrigger} />
        )}
      </TabsContent>

      <TabsContent
        value="settings"
        keepMounted
        className="flex-1 overflow-auto p-4 data-[state=inactive]:hidden"
      >
        {!agentId ? (
          <CreateModePlaceholder label={t('createModeLocked')} />
        ) : identityMode && onIdentityModeChange ? (
          <fieldset disabled={!canEdit}>
            <SettingsPanel
              agentId={agentId}
              imageUrl={agentImageUrl}
              agentImage={agentImage}
              active={tab === 'settings'}
              name={agentName}
              identityMode={identityMode}
              onIdentityModeChange={onIdentityModeChange}
              runtimePolicy={runtimePolicy ?? null}
              onRuntimePolicyChange={onRuntimePolicyChange}
              modelContextWindow={modelContextWindow ?? null}
              showSharedMemo={canEdit && tab === 'settings'}
              subAgentIds={subAgentIds}
            />
          </fieldset>
        ) : (
          <CreateModePlaceholder label={t('createModeLocked')} />
        )}
      </TabsContent>

      <TabsContent
        value="api"
        keepMounted
        className="flex-1 overflow-auto p-4 data-[state=inactive]:hidden"
      >
        {!agentId ? (
          <CreateModePlaceholder label={t('createModeLocked')} />
        ) : canDeploy ? (
          <ApiPanel agentId={agentId} agentName={agentName} />
        ) : null}
      </TabsContent>
    </Tabs>
  )
}

function CreateModePlaceholder({ label }: { label: string }) {
  return (
    <div className="moldy-muted-panel flex flex-1 items-center justify-center p-8 text-center">
      <p className="max-w-xs text-sm text-muted-foreground">{label}</p>
    </div>
  )
}
