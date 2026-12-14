'use client'

import { useEffect, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Provider as JotaiProvider } from 'jotai'
import { useTranslations } from 'next-intl'
import { AgUiRuntimeSection } from '@/components/chat/ag-ui-runtime-section'
import { MoldyInitialChatTurn } from '@/components/chat/moldy-initial-chat-turn'
import { Button } from '@/components/ui/button'
import { useIsMobile } from '@/hooks/use-mobile'
import { useChatHistoryDisplay } from '@/lib/ag-ui/use-chat-history-display'
import { useAssistantChatBinding, type AssistantConversation } from '@/lib/hooks/use-private-chat'
import { useSession } from '@/lib/auth/session'
import { useActiveOrganization } from '@/lib/hooks/use-organizations'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'
import { agentQueryKeys } from '@/lib/query-keys/agents'
import type { Message } from '@/lib/types'

import { AssistantWelcome, assistantImage, creationImage } from './assistant-welcome'
import type { AssistantChatOptions } from '../moldy-chat-options'

const emptyMessages: readonly Message[] = []
const idle = () => undefined

export function AssistantAgUiRuntime(props: AssistantChatOptions) {
  const { activeOrganization } = useActiveOrganization()
  const { data: user } = useSession()
  const { agentId, panel = 'settings', active = true } = props
  const t = useTranslations('chat.page')
  const scope = currentOrgScope()
  const binding = useAssistantChatBinding(activeOrganization?.id, user?.id, agentId, panel, active)
  if (!activeOrganization || !user || !isOrgScopeCurrent(scope)) return null
  if (binding.isError)
    return (
      <div role="alert" className="flex items-center gap-2 p-4 text-sm">
        {t('historyUnavailable')}
        <Button variant="outline" size="sm" onClick={() => void binding.refetch()}>
          {t('retryDraft')}
        </Button>
      </div>
    )
  if (!binding.data) return null
  return (
    <JotaiProvider key={`${scope.generation}:${binding.data.conversation_id}`}>
      <BoundAssistant {...props} binding={binding.data} active={active} panel={panel} />
    </JotaiProvider>
  )
}

function BoundAssistant(props: AssistantChatOptions & { readonly binding: AssistantConversation }) {
  const { binding, agentId, agentName, agentImageUrl, emptyContent, active, panel } = props
  const initialMessage = binding.initial_message ?? props.initialMessage
  const conversationId = binding.conversation_id
  const { display, onHistoryDisplay } = useChatHistoryDisplay(conversationId)
  const qc = useQueryClient()
  const container = useRef<HTMLDivElement>(null)
  const isMobile = useIsMobile()
  const restored = display !== undefined
  useEffect(() => {
    if (!active || panel !== 'global' || !isMobile || !restored) return
    const root = container.current
    if (!root) return
    const dialog = root.closest('[role="dialog"]') ?? root
    function stop() {
      cancelAnimationFrame(frame)
      observer.disconnect()
      dialog.removeEventListener('pointerdown', stop)
      dialog.removeEventListener('keydown', stop)
    }
    const focusWhenReady = () => {
      const composer = root.querySelector<HTMLTextAreaElement>(
        'textarea[data-moldy-composer-input="true"]:enabled',
      )
      if (!composer) return
      composer.focus({ preventScroll: true })
      if (document.activeElement === composer) stop()
    }
    // History may render a frame before the runtime enables the composer.
    const observer = new MutationObserver(focusWhenReady)
    const frame = requestAnimationFrame(() => {
      observer.observe(root, { childList: true, subtree: true, attributeFilter: ['disabled'] })
      focusWhenReady()
    })
    dialog.addEventListener('pointerdown', stop)
    dialog.addEventListener('keydown', stop)
    return stop
  }, [active, isMobile, panel, restored])
  const generation = currentOrgScope().generation
  const observedRevision = useRef<string | null>(null)
  const edit = display?.assistant_edit
  useEffect(() => {
    if (
      !edit ||
      edit.agent_id !== agentId ||
      observedRevision.current === edit.revision ||
      !isOrgScopeCurrent({ generation })
    )
      return
    observedRevision.current = edit.revision
    void qc.invalidateQueries({ queryKey: agentQueryKeys.detail(agentId) })
    void qc.invalidateQueries({ queryKey: agentQueryKeys.all })
  }, [agentId, edit, generation, qc])
  const firstTurn =
    initialMessage &&
    display &&
    display.messages.length === 0 &&
    !display.active_run &&
    !display.latest_run
  return (
    <div ref={container} className="flex min-h-0 flex-1 flex-col">
      <AgUiRuntimeSection
        agentId={binding.runtime_agent_id}
        conversationId={conversationId}
        onHistoryDisplay={onHistoryDisplay}
        onRuntimeStatusChange={idle}
        onStreamEnd={idle}
        serverLatestRun={display?.latest_run ?? null}
        serverMessages={display?.messages ?? emptyMessages}
        threadProps={{
          chatPreset: 'settingsAssistant',
          conversationId,
          agentImageUrl: agentImageUrl ?? (props.createMode ? creationImage : assistantImage),
          agentName,
          emptyContent: emptyContent ?? (
            <AssistantWelcome agentName={agentName} createMode={props.createMode} />
          ),
          threadHeader: firstTurn ? (
            <MoldyInitialChatTurn text={initialMessage} request="initialAssistantRequest" />
          ) : undefined,
        }}
      />
    </div>
  )
}
