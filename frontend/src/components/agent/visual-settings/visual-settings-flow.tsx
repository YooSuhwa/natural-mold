'use client'

import { useEffect, useMemo, useCallback } from 'react'
import { ReactFlow, useNodesState, useEdgesState, Panel } from '@xyflow/react'
import type { Node, Edge } from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { useFlowColorMode } from '@/components/shared/use-flow-color-mode'
import { useTranslations } from 'next-intl'
import { useCreateTrigger, useDeleteTrigger, useUpdateTrigger } from '@/lib/hooks/use-triggers'
import type {
  Agent,
  Model,
  Tool,
  Skill,
  AgentTrigger,
  MiddlewareRegistryItem,
  TriggerCreateRequest,
  TriggerUpdateRequest,
} from '@/lib/types'
import { AgentNode } from './nodes/agent-node'
import { ChannelsNode } from './nodes/channels-node'
import { SubagentsNode } from './nodes/subagents-node'
import { ToolboxNode } from './nodes/toolbox-node'
import { SkillsNode } from './nodes/skills-node'
import { MiddlewaresNode } from './nodes/middlewares-node'
import { ScheduleNode } from './nodes/schedule-node'

interface ControlledVisualState {
  name: string
  description: string
  systemPrompt: string
  modelId: string
  temperature: number
  topP: number
  maxTokens: number
  highReasoning: boolean
  selectedToolIds: Set<string>
  selectedMcpToolIds: Set<string>
  selectedSkillIds: Set<string>
  selectedSubAgentIds: Set<string>
  selectedMiddlewareTypes: Set<string>
}

interface ControlledVisualHandlers {
  onNameChange: (v: string) => void
  onDescriptionChange: (v: string) => void
  onSystemPromptChange: (v: string) => void
  onModelIdChange: (v: string) => void
  onTemperatureChange: (v: number) => void
  onTopPChange: (v: number) => void
  onMaxTokensChange: (v: number) => void
  onHighReasoningChange: (value: boolean) => void
  onToggleTool: (id: string) => void
  onToggleMcpTool: (id: string) => void
  onToggleSkill: (id: string) => void
  onToggleSubAgent: (id: string) => void
  onToggleMiddleware: (type: string) => void
}

export interface VisualSettingsFlowProps {
  agent?: Agent
  agentId?: string
  models: Model[]
  tools: Tool[]
  skills: Skill[]
  middlewares?: MiddlewareRegistryItem[]
  triggers?: AgentTrigger[]
  controlledState: ControlledVisualState
  controlledHandlers: ControlledVisualHandlers
}

const FLOW_EDGE = {
  schedule: 'var(--flow-edge-schedule)',
  toolbox: 'var(--flow-edge-toolbox)',
  subagents: 'var(--flow-edge-subagents)',
  skills: 'var(--flow-edge-skills)',
  middlewares: 'var(--flow-edge-middlewares)',
} as const

const EMPTY_TRIGGERS: AgentTrigger[] = []

function edgeStyle(stroke: string, active: boolean, opacity = 0.3): Edge['style'] {
  return active
    ? { stroke, strokeWidth: 2 }
    : { stroke, strokeWidth: 2, strokeDasharray: '5 5', opacity }
}

export function VisualSettingsFlow({
  agent,
  agentId,
  models,
  tools,
  skills,
  middlewares,
  triggers = EMPTY_TRIGGERS,
  controlledState,
  controlledHandlers,
}: VisualSettingsFlowProps) {
  const t = useTranslations('agent.visualSettings')
  const colorMode = useFlowColorMode()
  const { mutateAsync: createTriggerMutate, isPending: isCreatingTrigger } = useCreateTrigger(
    agentId ?? '',
  )
  const { mutateAsync: updateTriggerMutate, isPending: isUpdatingTrigger } = useUpdateTrigger(
    agentId ?? '',
  )
  const { mutate: deleteTriggerMutate, isPending: isDeletingTrigger } = useDeleteTrigger(
    agentId ?? '',
  )
  const handleCreateTrigger = useCallback(
    (data: TriggerCreateRequest) => {
      if (!agentId) return
      return createTriggerMutate(data)
    },
    [agentId, createTriggerMutate],
  )
  const handleUpdateTrigger = useCallback(
    (triggerId: string, data: TriggerUpdateRequest) => {
      if (!agentId) return
      return updateTriggerMutate({ triggerId, data })
    },
    [agentId, updateTriggerMutate],
  )
  const handleDeleteTrigger = useCallback(
    (triggerId: string) => {
      if (!agentId) return
      deleteTriggerMutate(triggerId)
    },
    [agentId, deleteTriggerMutate],
  )
  const isTriggerPending = isCreatingTrigger || isUpdatingTrigger || isDeletingTrigger

  const {
    name,
    description,
    systemPrompt,
    modelId,
    temperature,
    topP,
    maxTokens,
    highReasoning,
    selectedToolIds,
    selectedMcpToolIds,
    selectedSkillIds,
    selectedSubAgentIds,
    selectedMiddlewareTypes,
  } = controlledState
  const {
    onToggleTool: toggleTool,
    onToggleMcpTool: toggleMcpTool,
    onToggleSkill: toggleSkill,
    onToggleSubAgent: toggleSubAgent,
    onToggleMiddleware: toggleMiddleware,
  } = controlledHandlers

  const currentModelName = useMemo(() => {
    const found = models.find((m) => m.id === modelId)?.display_name
    if (found) return found
    return agent?.model?.display_name ?? ''
  }, [models, modelId, agent?.model?.display_name])

  const handleAgentNodeUpdate = useCallback(
    (data: {
      name: string
      description: string
      modelId: string
      systemPrompt: string
      temperature: number
      topP: number
      maxTokens: number
      highReasoning: boolean
    }) => {
      controlledHandlers.onNameChange(data.name)
      controlledHandlers.onDescriptionChange(data.description)
      controlledHandlers.onModelIdChange(data.modelId)
      controlledHandlers.onSystemPromptChange(data.systemPrompt)
      controlledHandlers.onTemperatureChange(data.temperature)
      controlledHandlers.onTopPChange(data.topP)
      controlledHandlers.onMaxTokensChange(data.maxTokens)
      controlledHandlers.onHighReasoningChange(data.highReasoning)
    },
    [controlledHandlers],
  )

  const nodeTypes = useMemo(
    () => ({
      agent: AgentNode,
      channels: ChannelsNode,
      subagents: SubagentsNode,
      toolbox: ToolboxNode,
      skills: SkillsNode,
      middlewares: MiddlewaresNode,
      schedule: ScheduleNode,
    }),
    [],
  )

  const initialNodes: Node[] = useMemo(
    () => [
      {
        id: 'schedule',
        type: 'schedule',
        position: { x: -510, y: 90 },
        data: {},
      },
      {
        id: 'channels',
        type: 'channels',
        position: { x: -510, y: 270 },
        data: {},
      },
      {
        id: 'agent',
        type: 'agent',
        position: { x: -165, y: 138 },
        data: {
          name,
          description,
          modelId,
          modelName: currentModelName,
          systemPrompt,
          temperature,
          topP,
          maxTokens,
          highReasoning,
          models,
          onUpdate: handleAgentNodeUpdate,
        },
      },
      {
        id: 'toolbox',
        type: 'toolbox',
        position: { x: 210, y: 0 },
        data: {
          allTools: tools,
          selectedToolIds,
          onToggleTool: toggleTool,
          selectedMcpToolIds,
          onToggleMcpTool: toggleMcpTool,
          allSkills: skills,
          selectedSkillIds,
          onToggleSkill: toggleSkill,
        },
      },
      {
        id: 'subagents',
        type: 'subagents',
        position: { x: 210, y: 175 },
        data: {
          selectedSubAgentIds,
          onToggleSubAgent: toggleSubAgent,
          currentAgentId: agentId ?? '',
        },
      },
      {
        id: 'skills',
        type: 'skills',
        position: { x: 210, y: 365 },
        data: { allSkills: skills, selectedSkillIds, onToggleSkill: toggleSkill },
      },
      {
        id: 'middlewares',
        type: 'middlewares',
        position: { x: 210, y: 540 },
        data: {
          allMiddlewares: middlewares,
          selectedTypes: selectedMiddlewareTypes,
          onToggleMiddleware: toggleMiddleware,
        },
      },
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  )

  const hasSchedules = triggers.length > 0
  const hasTools = selectedToolIds.size > 0
  const hasSkills = selectedSkillIds.size > 0
  const hasSubAgents = selectedSubAgentIds.size > 0
  const hasMiddlewares = selectedMiddlewareTypes.size > 0

  const computedEdges: Edge[] = useMemo(
    () => [
      {
        id: 'schedules-agent',
        source: 'schedule',
        target: 'agent',
        animated: hasSchedules,
        style: edgeStyle(FLOW_EDGE.schedule, hasSchedules, 0.25),
      },
      {
        id: 'channels-agent',
        source: 'channels',
        target: 'agent',
        style: edgeStyle(FLOW_EDGE.schedule, false, 0.25),
      },
      {
        id: 'agent-toolbox',
        source: 'agent',
        target: 'toolbox',
        animated: hasTools,
        style: edgeStyle(FLOW_EDGE.toolbox, hasTools),
      },
      {
        id: 'agent-subagents',
        source: 'agent',
        target: 'subagents',
        animated: hasSubAgents,
        style: edgeStyle(FLOW_EDGE.subagents, hasSubAgents),
      },
      {
        id: 'agent-skills',
        source: 'agent',
        target: 'skills',
        animated: hasSkills,
        style: edgeStyle(FLOW_EDGE.skills, hasSkills),
      },
      {
        id: 'agent-middlewares',
        source: 'agent',
        target: 'middlewares',
        animated: hasMiddlewares,
        style: edgeStyle(FLOW_EDGE.middlewares, hasMiddlewares),
      },
    ],
    [hasSchedules, hasTools, hasSkills, hasSubAgents, hasMiddlewares],
  )

  const [nodes, setNodes, onNodesChange] = useNodesState(initialNodes)
  const [edges, setEdges, onEdgesChange] = useEdgesState(computedEdges)

  useEffect(() => {
    setEdges(computedEdges)
  }, [computedEdges, setEdges])

  useEffect(() => {
    setNodes((nds) =>
      nds.map((node) => {
        if (node.id === 'agent') {
          return {
            ...node,
            data: {
              ...node.data,
              name,
              description,
              modelId,
              modelName: currentModelName,
              systemPrompt,
              temperature,
              topP,
              maxTokens,
              highReasoning,
              models,
              onUpdate: handleAgentNodeUpdate,
            },
          }
        }
        if (node.id === 'schedule') {
          return {
            ...node,
            data: {
              triggers,
              agentId: agentId ?? '',
              onCreateTrigger: handleCreateTrigger,
              onUpdateTrigger: handleUpdateTrigger,
              onDeleteTrigger: handleDeleteTrigger,
              isPending: isTriggerPending,
            },
          }
        }
        if (node.id === 'toolbox') {
          return {
            ...node,
            data: {
              allTools: tools,
              selectedToolIds,
              onToggleTool: toggleTool,
              selectedMcpToolIds,
              onToggleMcpTool: toggleMcpTool,
              allSkills: skills,
              selectedSkillIds,
              onToggleSkill: toggleSkill,
            },
          }
        }
        if (node.id === 'subagents') {
          return {
            ...node,
            data: {
              selectedSubAgentIds,
              onToggleSubAgent: toggleSubAgent,
              currentAgentId: agentId ?? '',
            },
          }
        }
        if (node.id === 'skills') {
          return {
            ...node,
            data: { allSkills: skills, selectedSkillIds, onToggleSkill: toggleSkill },
          }
        }
        if (node.id === 'middlewares') {
          return {
            ...node,
            data: {
              allMiddlewares: middlewares,
              selectedTypes: selectedMiddlewareTypes,
              onToggleMiddleware: toggleMiddleware,
            },
          }
        }
        return node
      }),
    )
  }, [
    name,
    description,
    modelId,
    currentModelName,
    systemPrompt,
    temperature,
    topP,
    maxTokens,
    highReasoning,
    models,
    handleAgentNodeUpdate,
    tools,
    skills,
    middlewares,
    selectedToolIds,
    selectedMcpToolIds,
    selectedSkillIds,
    selectedSubAgentIds,
    selectedMiddlewareTypes,
    toggleTool,
    toggleMcpTool,
    toggleSkill,
    toggleSubAgent,
    toggleMiddleware,
    agentId,
    triggers,
    handleCreateTrigger,
    handleUpdateTrigger,
    handleDeleteTrigger,
    isTriggerPending,
    setNodes,
  ])

  return (
    <div className="flex flex-1 flex-col overflow-hidden">
      <div className="flex-1">
        <ReactFlow
          className="moldy-visual-flow"
          colorMode={colorMode}
          nodes={nodes}
          edges={edges}
          onNodesChange={onNodesChange}
          onEdgesChange={onEdgesChange}
          nodeTypes={nodeTypes}
          fitView
          fitViewOptions={{ padding: 0.3 }}
          proOptions={{ hideAttribution: true }}
          nodesDraggable
          nodesConnectable={false}
          elementsSelectable={false}
        >
          <Panel position="bottom-center" className="text-xs text-muted-foreground">
            {t('canvas.hint')}
          </Panel>
        </ReactFlow>
      </div>
    </div>
  )
}
