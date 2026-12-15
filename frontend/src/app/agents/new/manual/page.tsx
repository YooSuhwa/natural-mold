'use client'

import { returnNewAgentToOffice } from '@/lib/office-builder-return'
import { useState, useEffect, useCallback, useMemo } from 'react'
import dynamic from 'next/dynamic'
import { useRouter } from 'next/navigation'
import { ArrowLeftIcon, ClipboardListIcon, Loader2Icon, WorkflowIcon } from 'lucide-react'
import { toast } from 'sonner'
import { useTranslations } from 'next-intl'
import { buildAgentCreateRequest } from '@/lib/agents/build-agent-create-request'
import { isRuntimePolicyCompatibleWithContextWindow } from '@/lib/agents/runtime-policy-validation'
import { useManualAssistantHandoff } from '@/lib/agents/use-manual-assistant-handoff'
import { useCreateAgent } from '@/lib/hooks/use-agents'
import { useModels } from '@/lib/hooks/use-models'
import { useAttachableTools } from '@/lib/hooks/use-attachable-tools'
import { useSkills } from '@/lib/hooks/use-skills'
import { useMiddlewares } from '@/lib/hooks/use-middlewares'
import type { AgentIdentityMode, RuntimePolicyV1 } from '@/lib/types'
import { toggleSetItem } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Tabs, TabsContent } from '@/components/ui/tabs'
import { LineTabsList, LineTabsTrigger } from '@/components/ui/line-tabs'
import { Skeleton } from '@/components/ui/skeleton'
import { AgentAvatar } from '@/components/agent/agent-avatar'
import { FormMode } from '@/app/agents/[agentId]/settings/_components/form-mode/form-mode'
import {
  RightPanel,
  type RightTab,
} from '@/app/agents/[agentId]/settings/_components/right-panel/right-panel'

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

export default function ManualCreationPage() {
  const router = useRouter()
  const t = useTranslations('agent.settings')
  const tNew = useTranslations('agent.new')
  const tCommon = useTranslations('common')
  const {
    data: models,
    isLoading: modelsLoading,
    isError: modelsError,
    refetch: refetchModels,
  } = useModels()
  const { data: tools } = useAttachableTools()
  const { data: skills } = useSkills()
  const { data: middlewares } = useMiddlewares()
  const createAgent = useCreateAgent()
  const handoff = useManualAssistantHandoff(true)

  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [systemPrompt, setSystemPrompt] = useState('')
  const [modelId, setModelId] = useState('')
  const [identityMode, setIdentityMode] = useState<AgentIdentityMode>('per_user')
  const [selectedToolIds, setSelectedToolIds] = useState<Set<string>>(new Set())
  const [selectedMcpToolIds, setSelectedMcpToolIds] = useState<Set<string>>(new Set())
  const [selectedSkillIds, setSelectedSkillIds] = useState<Set<string>>(new Set())
  const [selectedSubAgentIds, setSelectedSubAgentIds] = useState<Set<string>>(new Set())
  const [temperature, setTemperature] = useState(0.7)
  const [topP, setTopP] = useState(1.0)
  const [maxTokens, setMaxTokens] = useState(4096)
  const [highReasoning, setHighReasoning] = useState(false)
  const [selectedMiddlewareTypes, setSelectedMiddlewareTypes] = useState<Set<string>>(new Set())
  const [openerQuestions, setOpenerQuestions] = useState<string[]>([])
  const [runtimePolicy, setRuntimePolicy] = useState<RuntimePolicyV1 | null>(null)
  const [leftTab, setLeftTab] = useState<LeftTab>('form')
  const [rightTab, setRightTab] = useState<RightTab>('fix')

  const handleToggleTool = useCallback(
    (id: string) => setSelectedToolIds((prev) => toggleSetItem(prev, id)),
    [],
  )
  const handleToggleMcpTool = useCallback(
    (id: string) => setSelectedMcpToolIds((prev) => toggleSetItem(prev, id)),
    [],
  )
  const handleToggleSkill = useCallback(
    (id: string) => setSelectedSkillIds((prev) => toggleSetItem(prev, id)),
    [],
  )
  const handleToggleSubAgent = useCallback(
    (id: string) => setSelectedSubAgentIds((prev) => toggleSetItem(prev, id)),
    [],
  )
  const handleToggleMiddleware = useCallback(
    (type: string) => setSelectedMiddlewareTypes((prev) => toggleSetItem(prev, type)),
    [],
  )
  const handleResetModelParams = useCallback(() => {
    setTemperature(0.7)
    setTopP(1.0)
    setMaxTokens(4096)
    setHighReasoning(false)
  }, [])

  const visualControlledState = useMemo(
    () => ({
      name,
      description,
      systemPrompt,
      modelId,
      identityMode,
      temperature,
      topP,
      maxTokens,
      highReasoning,
      selectedToolIds,
      selectedMcpToolIds,
      selectedSkillIds,
      selectedSubAgentIds,
      selectedMiddlewareTypes,
    }),
    [
      name,
      description,
      systemPrompt,
      modelId,
      identityMode,
      temperature,
      topP,
      maxTokens,
      highReasoning,
      selectedToolIds,
      selectedMcpToolIds,
      selectedSkillIds,
      selectedSubAgentIds,
      selectedMiddlewareTypes,
    ],
  )

  const visualControlledHandlers = useMemo(
    () => ({
      onNameChange: setName,
      onDescriptionChange: setDescription,
      onSystemPromptChange: setSystemPrompt,
      onModelIdChange: setModelId,
      onIdentityModeChange: setIdentityMode,
      onTemperatureChange: setTemperature,
      onTopPChange: setTopP,
      onMaxTokensChange: setMaxTokens,
      onHighReasoningChange: setHighReasoning,
      onToggleTool: handleToggleTool,
      onToggleMcpTool: handleToggleMcpTool,
      onToggleSkill: handleToggleSkill,
      onToggleSubAgent: handleToggleSubAgent,
      onToggleMiddleware: handleToggleMiddleware,
    }),
    [
      handleToggleTool,
      handleToggleMcpTool,
      handleToggleSkill,
      handleToggleSubAgent,
      handleToggleMiddleware,
    ],
  )

  /* eslint-disable react-hooks/set-state-in-effect */
  useEffect(() => {
    if (!modelId && models && models.length > 0) {
      setModelId(models[0].id)
    }
  }, [models, modelId])
  /* eslint-enable react-hooks/set-state-in-effect */

  const selectedModelContextWindow = useMemo(
    () => models?.find((model) => model.id === modelId)?.context_window ?? null,
    [modelId, models],
  )
  const runtimePolicyCompatible = isRuntimePolicyCompatibleWithContextWindow(
    runtimePolicy,
    selectedModelContextWindow,
  )
  const canSave = name.trim().length > 0 && modelId.length > 0 && runtimePolicyCompatible

  function buildCreateRequest() {
    return buildAgentCreateRequest({
      name: name.trim() || t('defaultName'),
      description: description.trim() || undefined,
      systemPrompt,
      modelId,
      identityMode,
      toolIds: selectedToolIds,
      mcpToolIds: selectedMcpToolIds,
      skillIds: selectedSkillIds,
      subAgentIds: selectedSubAgentIds,
      middlewareTypes: selectedMiddlewareTypes,
      temperature,
      topP,
      maxTokens,
      highReasoning,
      openerQuestions,
      runtimePolicy,
    })
  }

  async function handleSave() {
    if (!runtimePolicyCompatible) {
      toast.error(t('runtimePolicy.summarization.invalidCurrent'))
      return
    }
    try {
      const created = await createAgent.mutateAsync(buildCreateRequest())
      toast.success(t('toast.saved'))
      if (!returnNewAgentToOffice(created.id)) router.replace(`/agents/${created.id}/settings`)
    } catch {
      toast.error(t('toast.saveFailed'))
    }
  }

  async function handleCreateModeFirstMessage(msg: string) {
    if (!runtimePolicyCompatible) {
      toast.error(t('runtimePolicy.summarization.invalidCurrent'))
      return
    }
    try {
      await handoff.start(buildCreateRequest(), msg)
    } catch {
      toast.error(t('toast.saveFailed'))
    }
  }

  if (modelsLoading) {
    return (
      <div className="flex flex-1 flex-col gap-4 p-6">
        <Skeleton className="h-10 w-full" />
        <Skeleton className="h-[calc(100vh-10rem)] w-full" />
      </div>
    )
  }

  if (modelsError || !models?.length) {
    return (
      <div className="flex flex-1 items-center justify-center p-6">
        <section className="moldy-panel flex w-full max-w-md flex-col items-center gap-3 p-6 text-center">
          <h1 className="text-lg font-semibold">{tCommon('errorState.title')}</h1>
          <p className="text-sm text-muted-foreground">{t('modelsUnavailable')}</p>
          <Button type="button" variant="outline" onClick={() => void refetchModels()}>
            {tCommon('errorState.retry')}
          </Button>
        </section>
      </div>
    )
  }

  return (
    <div className="flex flex-1 flex-col overflow-hidden">
      <header className="flex flex-wrap items-start gap-2 border-b px-3 py-3 md:gap-3 md:px-6">
        <h1 className="sr-only">{tNew('pageTitle')}</h1>
        <Button variant="ghost" size="icon-sm" onClick={() => router.back()} aria-label={t('back')}>
          <ArrowLeftIcon className="size-4" />
        </Button>
        <AgentAvatar imageUrl={null} name={name} size="sm" />
        <div className="flex min-w-0 flex-1 basis-1/2 flex-col gap-0.5 md:basis-auto">
          <Input
            aria-label={t('name')}
            value={name}
            onChange={(e) => setName(e.target.value)}
            className="h-8 rounded-md border-0 bg-transparent px-2 text-lg font-semibold shadow-none transition-colors hover:bg-muted/30 focus-visible:bg-muted/40"
            placeholder={t('namePlaceholder')}
          />
          <Input
            aria-label={t('description')}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            className="h-7 rounded-md border-0 bg-transparent px-2 text-xs text-muted-foreground shadow-none transition-colors hover:bg-muted/30 focus-visible:bg-muted/40"
            placeholder={t('descriptionPlaceholder')}
          />
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <Button
            onClick={handleSave}
            disabled={!canSave || createAgent.isPending || handoff.isPending || handoff.canRetry}
          >
            {createAgent.isPending ? <Loader2Icon className="mr-1 size-4 animate-spin" /> : null}
            {t('save')}
          </Button>
        </div>
      </header>

      {handoff.canRetry && (
        <div role="alert" className="flex items-center gap-3 border-b px-6 py-2 text-sm">
          {t('toast.saveFailed')}
          <Button variant="outline" size="sm" onClick={handoff.retry}>
            {tCommon('errorState.retry')}
          </Button>
        </div>
      )}

      <div className="grid flex-1 grid-cols-1 overflow-hidden lg:grid-cols-2">
        <section className="flex min-h-0 flex-col overflow-hidden border-b lg:border-b-0 lg:border-r">
          <Tabs
            value={leftTab}
            onValueChange={(v) => setLeftTab(v as LeftTab)}
            className="flex min-h-0 flex-1 flex-col"
          >
            <div className="sticky top-0 z-10 flex justify-center overflow-hidden bg-background">
              <LineTabsList>
                <LineTabsTrigger value="form" className="gap-1">
                  <ClipboardListIcon className="size-3.5" />
                  {t('tabs.form')}
                </LineTabsTrigger>
                <LineTabsTrigger value="visual" className="gap-1">
                  <WorkflowIcon className="size-3.5" />
                  {t('tabs.visual')}
                </LineTabsTrigger>
              </LineTabsList>
            </div>
            <TabsContent value="form" className="flex flex-1 min-h-0 flex-col overflow-hidden">
              <FormMode
                systemPrompt={systemPrompt}
                onSystemPromptChange={setSystemPrompt}
                selectedSubAgentIds={selectedSubAgentIds}
                onToggleSubAgent={(id) => setSelectedSubAgentIds((prev) => toggleSetItem(prev, id))}
                currentAgentId=""
                modelId={modelId}
                onModelIdChange={setModelId}
                temperature={temperature}
                onTemperatureChange={setTemperature}
                topP={topP}
                onTopPChange={setTopP}
                maxTokens={maxTokens}
                onMaxTokensChange={setMaxTokens}
                highReasoning={highReasoning}
                onHighReasoningChange={setHighReasoning}
                onResetModelParams={handleResetModelParams}
                selectedToolIds={selectedToolIds}
                onToggleTool={handleToggleTool}
                selectedMcpToolIds={selectedMcpToolIds}
                onToggleMcpTool={handleToggleMcpTool}
                selectedSkillIds={selectedSkillIds}
                onToggleSkill={handleToggleSkill}
                selectedMiddlewareTypes={selectedMiddlewareTypes}
                onToggleMiddleware={handleToggleMiddleware}
                runtimePolicy={runtimePolicy}
                onRuntimePolicyChange={setRuntimePolicy}
                modelContextWindow={selectedModelContextWindow}
              />
            </TabsContent>
            <TabsContent
              value="visual"
              className="flex flex-1 min-h-0 flex-col overflow-hidden p-0"
            >
              {leftTab === 'visual' ? (
                <VisualSettingsIsland
                  models={models}
                  tools={tools ?? EMPTY_RESOURCE_LIST}
                  skills={skills ?? EMPTY_RESOURCE_LIST}
                  middlewares={middlewares}
                  mode="create"
                  embedded
                  controlledState={visualControlledState}
                  controlledHandlers={visualControlledHandlers}
                />
              ) : null}
            </TabsContent>
          </Tabs>
        </section>

        <section className="flex min-h-0 flex-col overflow-hidden">
          <RightPanel
            tab={rightTab}
            onTabChange={setRightTab}
            agentId=""
            agentName={name}
            agentImageUrl={null}
            openerQuestions={openerQuestions}
            onOpenerQuestionsChange={setOpenerQuestions}
            onRequestDeleteTrigger={() => {}}
            createMode
            onCreateModeFirstMessage={handleCreateModeFirstMessage}
          />
        </section>
      </div>
    </div>
  )
}
