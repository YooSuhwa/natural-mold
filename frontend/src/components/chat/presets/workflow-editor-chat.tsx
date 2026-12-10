'use client'

import { useCallback, useMemo } from 'react'
import { ComposerPrimitive, useAuiState } from '@assistant-ui/react'
import { Provider as JotaiProvider } from 'jotai'
import { SendIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { AgUiRuntimeSection } from '@/components/chat/ag-ui-runtime-section'
import { ImeSafeComposerInput } from '@/components/chat/ime-safe-composer-input'
import { WorkflowEditorReviewContext } from '@/components/chat/tool-ui/workflow-editor-proposal'
import { Button } from '@/components/ui/button'
import { useSession } from '@/lib/auth/session'
import { useChatHistoryDisplay } from '@/lib/ag-ui/use-chat-history-display'
import { useActiveOrganization } from '@/lib/hooks/use-organizations'
import { useWorkflowEditorBinding, useWorkflowEditProposal } from '@/lib/hooks/use-workflows'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'
import type { Message } from '@/lib/types'
import type { WorkflowChatOptions } from '../moldy-chat-options'

const emptyMessages: readonly Message[] = []
const idle = () => undefined

export function AgUiWorkflowEditor(props: WorkflowChatOptions) {
  const { activeOrganization } = useActiveOrganization()
  const { data: user } = useSession()
  const scope = currentOrgScope()
  const t = useTranslations('workflows.ai')
  const tc = useTranslations('common')
  const binding = useWorkflowEditorBinding(
    props.workflowId,
    activeOrganization?.id,
    user?.id,
    props.authorized,
  )
  if (!props.authorized || !activeOrganization || !user || !isOrgScopeCurrent(scope)) return null
  if (binding.isError)
    return (
      <div role="alert" className="flex items-center gap-2 text-sm">
        {t('failed')}
        <Button size="sm" variant="outline" onClick={() => void binding.refetch()}>
          {tc('retry')}
        </Button>
      </div>
    )
  if (!binding.data) return null
  return (
    <JotaiProvider key={`${scope.generation}:${binding.data.conversation_id}`}>
      <BoundEditorChat
        {...props}
        conversationId={binding.data.conversation_id}
        runtimeAgentId={binding.data.runtime_agent_id}
      />
    </JotaiProvider>
  )
}

function BoundEditorChat({
  workflowId,
  conversationId,
  runtimeAgentId,
  revision,
  canSend,
  hasProposal,
  onProposal,
  onReview,
}: WorkflowChatOptions & { readonly conversationId: string; readonly runtimeAgentId: string }) {
  const t = useTranslations('workflows.ai')
  const { display, onHistoryDisplay } = useChatHistoryDisplay(conversationId)
  const { mutateAsync: getProposal, isPending } = useWorkflowEditProposal(workflowId)
  const review = useCallback(
    (id: string, baseRevision: number) => {
      if (!canSend || baseRevision !== revision) {
        toast.error(t('stale'))
        return
      }
      const scope = currentOrgScope()
      void getProposal(id)
        .then(({ proposal: saved, draftRevision }) => {
          if (!isOrgScopeCurrent(scope)) return
          if (
            saved.proposal_id !== id ||
            saved.base_revision !== baseRevision ||
            draftRevision !== baseRevision ||
            !saved.definition
          ) {
            toast.error(t('stale'))
            return
          }
          onProposal(saved)
          onReview()
        })
        .catch(() => {
          if (isOrgScopeCurrent(scope)) toast.error(t('failed'))
        })
    },
    [canSend, getProposal, onProposal, onReview, revision, t],
  )
  const context = useMemo(() => ({ review, isLoading: isPending }), [review, isPending])
  const composer = <WorkflowEditorComposer disabled={!canSend || hasProposal} />
  const emptyContent = <p className="p-3 text-sm text-muted-foreground">{t('empty')}</p>
  return (
    <div className="flex min-h-96 flex-1 flex-col gap-2">
      <p className="text-xs text-muted-foreground">{t('privacy')}</p>
      {!canSend && <p className="text-xs text-muted-foreground">{t('needsSave')}</p>}
      <WorkflowEditorReviewContext.Provider value={context}>
        <AgUiRuntimeSection
          agentId={runtimeAgentId}
          conversationId={conversationId}
          onHistoryDisplay={onHistoryDisplay}
          onRuntimeStatusChange={idle}
          onStreamEnd={idle}
          serverLatestRun={display?.latest_run ?? null}
          serverMessages={display?.messages ?? emptyMessages}
          sendDisabled={!canSend || hasProposal}
          workflowDraftRevision={revision}
          threadProps={{
            agentName: t('assistant'),
            chatPreset: 'workflowEditor',
            transcriptLabel: t('conversation'),
            composer,
            emptyContent,
          }}
        />
      </WorkflowEditorReviewContext.Provider>
    </div>
  )
}

function WorkflowEditorComposer({ disabled }: { readonly disabled: boolean }) {
  const t = useTranslations('workflows.ai')
  const running = useAuiState((state) => state.thread.isRunning)
  return (
    <ComposerPrimitive.Root className="flex flex-col gap-2 px-4 pb-4">
      <ImeSafeComposerInput
        aria-label={t('input')}
        placeholder={t('placeholder')}
        disabled={disabled || running}
        rows={3}
        maxLength={4000}
        submitMode="ctrlEnter"
        addAttachmentOnPaste={false}
        className="moldy-chat-card w-full resize-y px-3 py-2 text-sm"
      />
      <ComposerPrimitive.Send asChild disabled={disabled || running}>
        <Button size="sm" type="submit" className="self-end">
          <SendIcon className="size-4" aria-hidden />
          {running ? t('sending') : t('send')}
        </Button>
      </ComposerPrimitive.Send>
    </ComposerPrimitive.Root>
  )
}
