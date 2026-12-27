'use client'

import { use, useState, useEffect, useMemo } from 'react'
import { AgentWorkflowTools } from '@/features/workflows/components/agent-workflow-tools'
import { AgentWorkflowUsage } from '@/features/workflows/components/agent-workflow-usage'
import dynamic from 'next/dynamic'
import { useRouter } from 'next/navigation'
import { ClipboardListIcon, WorkflowIcon } from 'lucide-react'
import { toast } from 'sonner'
import { useTranslations } from 'next-intl'
import { consumeFixInitialMessage } from '@/lib/agents/fix-message-handoff'
import { isRuntimePolicyCompatibleWithContextWindow } from '@/lib/agents/runtime-policy-validation'
import { ApiError } from '@/lib/api/client'
import { useAgent, useUpdateAgent, useDeleteAgent } from '@/lib/hooks/use-agents'
import { Tabs, TabsList, TabsTrigger, TabsContent } from '@/components/ui/tabs'
import { Skeleton } from '@/components/ui/skeleton'
import { useModels } from '@/lib/hooks/use-models'
import { useAttachableTools } from '@/lib/hooks/use-attachable-tools'
import { useSkills } from '@/lib/hooks/use-skills'
import { useMiddlewares } from '@/lib/hooks/use-middlewares'
import { useTriggers, useDeleteTrigger } from '@/lib/hooks/use-triggers'
import { ErrorState } from '@/components/shared/error-state'
import { OverlapConfirmDialog } from './_components/overlap-confirm-dialog'
import { SettingsFormMode } from './_components/settings-form-mode'
import { RightPanel, type RightTab } from './_components/right-panel/right-panel'
import {
  SettingsConfirmDialogs,
  type TriggerDeleteTarget,
} from './_components/settings-confirm-dialogs'
import { SettingsHeader, SettingsLoading } from './_components/settings-header'
import { useSettingsLeaveGuard } from './_hooks/use-settings-leave-guard'
import { useVisualControlled } from './_hooks/use-visual-controlled'
import { useAgentSettingsDraft } from './_hooks/use-agent-settings-draft'
import { savedSettingsVersion, UnseenChangeError } from './_lib/agent-settings-draft'
import { HiddenLinksNotice } from '@/components/agent/hidden-links-notice'
import { SkillToolNotice } from '@/components/agent/skill-tool-notice'
import { useAgentAccess } from '@/components/agent/agent-access-context'
import { personalAccountUses } from '@/components/sharing/share-error'
import { DelegationDeclinedError } from '@/lib/sharing/delegation-confirm-request'

type LeftTab = 'form' | 'visual'

function VisualFlowLoading() {
  return (
    <div className="flex h-full min-h-[420px] flex-col gap-3 p-4">
      <Skeleton className="h-9 w-48" />
      <Skeleton className="moldy-skeleton-card min-h-0 flex-1" />
    </div>
  )
}

const VisualSettingsIsland = dynamic(
  () =>
    import('@/components/agent/visual-settings/visual-settings-island').then(
      (mod) => mod.VisualSettingsIsland,
    ),
  {
    ssr: false,
    loading: () => <VisualFlowLoading />,
  },
)

const EMPTY_RESOURCE_LIST: never[] = []

export default function AgentSettingsPage({ params }: { params: Promise<{ agentId: string }> }) {
  const { agentId } = use(params)
  const router = useRouter()
  const t = useTranslations('agent.settings')
  const {
    data: agent,
    isLoading: agentLoading,
    isError: agentLoadError,
    refetch: refetchAgent,
  } = useAgent(agentId)
  const { data: models } = useModels()
  const { data: tools } = useAttachableTools(agent?.tools)
  const { data: skills } = useSkills()
  const { data: middlewares } = useMiddlewares()
  const { data: triggers } = useTriggers(agentId)
  const {
    draft,
    actions: draftActions,
    isDirty,
    updateRequest,
    overlaps,
    unsure,
    markSent,
    markSaved,
    markFailed,
    rebase,
  } = useAgentSettingsDraft(agent)
  const updateAgent = useUpdateAgent(agentId, agent, rebase)
  const deleteAgent = useDeleteAgent()
  const deleteTrigger = useDeleteTrigger(agentId)

  const selectedModelContextWindow = useMemo(() => {
    const catalogModel = models?.find((model) => model.id === draft.modelId)
    if (catalogModel) return catalogModel.context_window
    if (agent?.model?.id === draft.modelId) return agent.model.context_window ?? null
    return null
  }, [agent?.model, draft.modelId, models])
  const runtimePolicyCompatible = isRuntimePolicyCompatibleWithContextWindow(
    draft.runtimePolicy,
    selectedModelContextWindow,
  )
  const savedAgentVersion = useMemo(() => agent && savedSettingsVersion(agent), [agent])

  const [leftTab, setLeftTab] = useState<LeftTab>('form')
  const access = useAgentAccess()
  const [rightTab, setRightTab] = useState<RightTab>(access.canEdit ? 'fix' : 'opener')
  const [initialFixMessage, setInitialFixMessage] = useState<string | undefined>()
  const [justCreated, setJustCreated] = useState(false)
  const [overlapConfirmOpen, setOverlapConfirmOpen] = useState(false)
  const [deleteAgentConfirmOpen, setDeleteAgentConfirmOpen] = useState(false)
  const [deletingTriggerTarget, setDeletingTriggerTarget] = useState<TriggerDeleteTarget | null>(
    null,
  )

  const { state: visualControlledState, handlers: visualControlledHandlers } = useVisualControlled(
    draft,
    draftActions,
  )

  /* eslint-disable react-hooks/set-state-in-effect */
  useEffect(() => {
    const msg = consumeFixInitialMessage()
    if (msg) {
      setInitialFixMessage(msg)
      setRightTab(access.canEdit ? 'fix' : 'opener')
      setJustCreated(true)
    }
  }, [access.canEdit])
  /* eslint-enable react-hooks/set-state-in-effect */

  const { handleBack, dialog: leaveDialog } = useSettingsLeaveGuard(agentId, isDirty)

  const needsConfirm = overlaps.length > 0 || unsure.length > 0
  if (overlapConfirmOpen && !needsConfirm) setOverlapConfirmOpen(false)

  function handleSave() {
    if (!runtimePolicyCompatible) {
      toast.error(t('runtimePolicy.summarization.invalidCurrent'))
      return
    }
    if (needsConfirm) setOverlapConfirmOpen(true)
    else void save()
  }

  async function save() {
    setOverlapConfirmOpen(false)
    markSent()
    try {
      markSaved(await updateAgent.mutateAsync(updateRequest))
      toast.success(t('toast.saved'))
    } catch (error) {
      markFailed(error)
      if (error instanceof DelegationDeclinedError) return
      const unseen = error instanceof UnseenChangeError
      if (unseen || (error instanceof ApiError && error.code === 'stale_version')) {
        toast.error(t(unseen ? 'toast.changedMeanwhile' : 'toast.changedFirst'), {
          description: t('toast.changedFirstNext'),
          duration: 8000,
        })
        return
      }
      if (error instanceof ApiError && error.code === 'owner_only_settings') {
        const settings = (error.details as { settings?: string[] } | undefined)?.settings ?? []
        const names = settings.map((name) =>
          t.has(`ownerOnly.names.${name}`) ? t(`ownerOnly.names.${name}`) : name,
        )
        toast.error(t('toast.ownerOnly'), {
          description: t('toast.ownerOnlyHint', { names: names.join(', ') }),
          duration: 10000,
        })
        return
      }
      if (error instanceof ApiError && error.code === 'model_key_mismatch') {
        toast.error(t('toast.modelKey'), { description: t('toast.modelKeyHint'), duration: 10000 })
        return
      }
      const personal = new Set(personalAccountUses(error).map((use) => use.name))
      if (personal.size === 0) {
        toast.error(t('toast.saveFailed'))
        return
      }
      toast.error(t('toast.personalAccountShared'), {
        description: t('toast.personalAccountSharedHint', { names: [...personal].join(', ') }),
        duration: 10000,
      })
    }
  }

  async function handleDelete() {
    try {
      await deleteAgent.mutateAsync(agentId)
      router.push('/')
    } catch {
      toast.error(t('toast.deleteFailed'))
    }
  }

  if (agentLoading) return <SettingsLoading />

  if (agentLoadError && !agent) {
    return (
      <div className="flex flex-1 items-center justify-center p-6">
        <ErrorState description={t('loadUnavailable')} onRetry={() => void refetchAgent()} />
      </div>
    )
  }

  return (
    <div className="moldy-app-surface flex flex-1 flex-col overflow-hidden">
      {leaveDialog}
      <SettingsHeader
        status={agent?.status ?? 'unknown'}
        agentId={agentId}
        agentName={agent?.name ?? ''}
        imageUrl={agent?.image_url ?? null}
        myPermissions={agent?.my_permissions}
        name={draft.name}
        onNameChange={draftActions.setName}
        description={draft.description}
        onDescriptionChange={draftActions.setDescription}
        onBack={handleBack}
        onRequestDelete={() => setDeleteAgentConfirmOpen(true)}
        onSave={handleSave}
        saving={updateAgent.isPending}
        saveDisabled={updateAgent.isPending || !isDirty || !runtimePolicyCompatible}
      />

      <AgentWorkflowUsage agentId={agentId} />
      <AgentWorkflowTools agentId={agentId} />
      <div className="grid flex-1 grid-cols-1 content-start gap-3 overflow-x-hidden overflow-y-auto p-3 lg:grid-cols-2 lg:content-stretch lg:overflow-hidden">
        <section className="moldy-panel flex min-h-176 min-w-0 flex-col overflow-hidden lg:min-h-0">
          <Tabs
            value={leftTab}
            onValueChange={(v) => setLeftTab(v as LeftTab)}
            className="flex min-h-0 flex-1 flex-col"
          >
            <div className="sticky top-0 z-10 flex justify-center overflow-hidden border-b border-border/60 bg-card/55">
              <TabsList variant="line" className="h-auto">
                <TabsTrigger
                  value="form"
                  className="gap-1 px-4 py-2.5 after:bg-primary-strong data-active:text-primary-strong-text"
                >
                  <ClipboardListIcon className="size-3.5" />
                  {t('tabs.form')}
                </TabsTrigger>
                <TabsTrigger
                  value="visual"
                  className="gap-1 px-4 py-2.5 after:bg-primary-strong data-active:text-primary-strong-text"
                >
                  <WorkflowIcon className="size-3.5" />
                  {t('tabs.visual')}
                </TabsTrigger>
              </TabsList>
            </div>
            <SkillToolNotice
              agentId={agentId}
              selectedSkillIds={draft.selectedSkillIds}
              selectedToolIds={draft.selectedToolIds}
              onToggleTool={draftActions.toggleTool}
              selectedMcpToolIds={draft.selectedMcpToolIds}
              onToggleMcpTool={draftActions.toggleMcpTool}
            />
            <TabsContent value="form" className="flex flex-1 min-h-0 flex-col overflow-hidden">
              <SettingsFormMode
                agentId={agentId}
                draft={draft}
                actions={draftActions}
                toolManifest={
                  agent?.tool_manifest_prompt_active
                    ? { agentId, savedSystemPrompt: agent.system_prompt ?? '' }
                    : undefined
                }
              />
            </TabsContent>
            <TabsContent
              value="visual"
              className="flex flex-1 min-h-0 flex-col overflow-hidden p-0"
            >
              <HiddenLinksNotice agentId={agentId} />
              {leftTab === 'visual' && agent ? (
                <VisualSettingsIsland
                  agent={agent}
                  agentId={agentId}
                  models={models ?? EMPTY_RESOURCE_LIST}
                  tools={tools ?? EMPTY_RESOURCE_LIST}
                  skills={skills ?? EMPTY_RESOURCE_LIST}
                  middlewares={middlewares}
                  triggers={triggers ?? EMPTY_RESOURCE_LIST}
                  controlledState={visualControlledState}
                  controlledHandlers={visualControlledHandlers}
                />
              ) : null}
            </TabsContent>
          </Tabs>
        </section>

        <section className="moldy-panel flex min-h-176 min-w-0 flex-col overflow-hidden lg:min-h-0">
          <RightPanel
            tab={rightTab}
            onTabChange={setRightTab}
            agentId={agentId}
            agentName={agent?.name ?? ''}
            agentImageUrl={agent?.image_url ?? null}
            agentImage={agent}
            savedAgentVersion={savedAgentVersion}
            identityMode={draft.identityMode}
            onIdentityModeChange={draftActions.setIdentityMode}
            runtimePolicy={draft.runtimePolicy}
            onRuntimePolicyChange={draftActions.setRuntimePolicy}
            modelContextWindow={selectedModelContextWindow}
            subAgentIds={draft.selectedSubAgentIds}
            openerQuestions={draft.openerQuestions}
            onOpenerQuestionsChange={draftActions.setOpenerQuestions}
            onRequestDeleteTrigger={setDeletingTriggerTarget}
            initialFixMessage={initialFixMessage}
            createMode={justCreated}
          />
        </section>
      </div>

      <OverlapConfirmDialog
        agentId={agentId}
        overlaps={overlaps}
        unsure={unsure}
        shared={agent?.my_permissions !== undefined}
        open={overlapConfirmOpen}
        onOpenChange={setOverlapConfirmOpen}
        onConfirm={() => void save()}
      />
      <SettingsConfirmDialogs
        deleteAgentOpen={deleteAgentConfirmOpen}
        onDeleteAgentOpenChange={setDeleteAgentConfirmOpen}
        deletingAgent={deleteAgent.isPending}
        onConfirmDeleteAgent={handleDelete}
        triggerTarget={deletingTriggerTarget}
        onTriggerTargetChange={setDeletingTriggerTarget}
        deletingTrigger={deleteTrigger.isPending}
        onConfirmDeleteTrigger={(id) => deleteTrigger.mutate(id)}
      />
    </div>
  )
}
