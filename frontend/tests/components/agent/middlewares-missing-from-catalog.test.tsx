import { ReactFlowProvider } from '@xyflow/react'
import { useState, type ComponentType } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ToolsMiddlewaresGrid } from '@/app/agents/[agentId]/settings/_components/form-mode/tools-middlewares-grid'
import { useAgentSettingsDraft } from '@/app/agents/[agentId]/settings/_hooks/use-agent-settings-draft'
import { MiddlewaresDialog } from '@/components/agent/visual-settings/dialogs/middlewares-dialog'
import { MiddlewaresNode } from '@/components/agent/visual-settings/nodes/middlewares-node'
import { VisualSettingsFlow } from '@/components/agent/visual-settings/visual-settings-flow'
import type { Agent, AgentUpdateRequest, MiddlewareRegistryItem } from '@/lib/types'
import { toggleSetItem } from '@/lib/utils'

import { mockAgent } from '../../mocks/fixtures'
import { render, screen, userEvent, within } from '../../test-utils'

// What useMiddlewares() returns: no data while the catalog loads, nor once its request failed.
const catalog = vi.hoisted(() => ({
  data: undefined as MiddlewareRegistryItem[] | undefined,
  isError: false,
  refetch: vi.fn(),
}))

vi.mock('@/lib/hooks/use-middlewares', () => ({
  useMiddlewares: () => ({
    data: catalog.data,
    isError: catalog.isError,
    refetch: catalog.refetch,
  }),
}))
vi.mock('@/lib/hooks/use-attachable-tools', () => ({ useAttachableTools: () => ({ data: [] }) }))
vi.mock('@/lib/hooks/use-skills', () => ({ useSkills: () => ({ data: [] }) }))
vi.mock('@/lib/hooks/use-mcp-servers', () => ({ useAllMcpTools: () => ({ data: [] }) }))
// The canvas needs a measured layout: render only the middlewares node the flow builds.
vi.mock('@xyflow/react', async (importOriginal) => {
  const { createElement } = await import('react')
  return {
    ...(await importOriginal<typeof import('@xyflow/react')>()),
    ReactFlow: ({
      nodes,
      nodeTypes,
    }: {
      nodes: { id: string; data: unknown }[]
      nodeTypes: Record<string, ComponentType<{ data: unknown }>>
    }) => {
      const node = nodes.find((candidate) => candidate.id === 'middlewares')
      return node ? createElement(nodeTypes.middlewares, { data: node.data }) : null
    },
  }
})

const item = (type: string, display: string): MiddlewareRegistryItem => ({
  type,
  name: type,
  display_name: display,
  description: `${display} 설명`,
  category: 'reliability',
  config_schema: {},
  provider_specific: null,
})
const CATALOG: MiddlewareRegistryItem[] = [
  item('tool_retry', '도구 재시도'),
  item('model_call_limit', '모델 호출 제한'),
]
// summarization is a type the runtime adds itself, so the catalog hides it.
const AGENT: Agent = {
  ...mockAgent,
  tools: [],
  middleware_configs: [
    { type: 'tool_retry', params: { max_retries: 3 } },
    { type: 'summarization', params: { trigger: ['tokens', 4000] } },
  ],
}
const SAVED_TYPES = ['tool_retry', 'summarization']
// An agent whose only saved middleware is one the catalog does not list.
const ONLY_UNLISTED: Agent = {
  ...AGENT,
  middleware_configs: [{ type: 'summarization', params: { trigger: ['tokens', 4000] } }],
}
const NOTE = /미들웨어 목록에 없는 항목이라/
// What the canvas node and the settings form box say when no middleware is selected.
const NONE_CONNECTED = '연결된 미들웨어 없음'
const LOAD_FAILED = '미들웨어 목록을 불러오지 못했습니다.'

afterEach(() => {
  catalog.data = undefined
  catalog.isError = false
  catalog.refetch.mockClear()
})

function useSelectedTypes(saved: readonly string[]) {
  const [types, setTypes] = useState(() => new Set(saved))
  const toggle = (type: string) => setTypes((prev) => toggleSetItem(prev, type))
  return { types, toggle }
}

interface EditorProps {
  provided?: MiddlewareRegistryItem[]
  saved?: readonly string[]
}

function Dialog({ provided, saved = SAVED_TYPES }: EditorProps) {
  const { types, toggle } = useSelectedTypes(saved)
  return (
    <MiddlewaresDialog
      open
      onOpenChange={() => {}}
      selectedTypes={types}
      onToggleMiddleware={toggle}
      allMiddlewares={provided}
    />
  )
}

function Node({ provided, saved = SAVED_TYPES }: EditorProps) {
  const { types, toggle } = useSelectedTypes(saved)
  return (
    <ReactFlowProvider>
      <MiddlewaresNode
        data={{ allMiddlewares: provided, selectedTypes: types, onToggleMiddleware: toggle }}
      />
    </ReactFlowProvider>
  )
}

/** The canvas as the settings pages render it: no catalog until it has loaded. */
function Canvas({ middlewares }: { middlewares?: MiddlewareRegistryItem[] }) {
  return (
    <ReactFlowProvider>
      <VisualSettingsFlow
        agent={AGENT}
        agentId={AGENT.id}
        models={[]}
        tools={[]}
        skills={[]}
        middlewares={middlewares}
      />
    </ReactFlowProvider>
  )
}

/** The settings form's middleware box over the draft the settings page saves. */
function SettingsForm({
  agent = AGENT,
  onSave,
}: {
  agent?: Agent
  onSave: (request: AgentUpdateRequest) => void
}) {
  const { draft, actions, updateRequest } = useAgentSettingsDraft(agent)
  return (
    <>
      <ToolsMiddlewaresGrid
        selectedToolIds={draft.selectedToolIds}
        onToggleTool={actions.toggleTool}
        selectedMcpToolIds={draft.selectedMcpToolIds}
        onToggleMcpTool={actions.toggleMcpTool}
        selectedSkillIds={draft.selectedSkillIds}
        onToggleSkill={actions.toggleSkill}
        selectedMiddlewareTypes={draft.selectedMiddlewareTypes}
        onToggleMiddleware={actions.toggleMiddleware}
      />
      <button type="button" onClick={() => onSave(updateRequest)}>
        save
      </button>
    </>
  )
}

/** The node or form row whose name is ``text``. */
function rowOf(text: string): HTMLElement {
  const row = screen.getByText(text).closest('div')
  if (!row) throw new Error(`no row is named ${text}`)
  return row
}

/** Loading placeholders on the page (the dialog renders in a portal). */
function skeletonCount(): number {
  return document.querySelectorAll("[data-slot='skeleton']").length
}

describe('a saved middleware type the catalog does not list', () => {
  it('is listed in the dialog with the note, removable, and never offered for adding', async () => {
    const user = userEvent.setup()
    render(<Dialog provided={CATALOG} />)

    expect(screen.getByText('현재 선택 (2)')).toBeInTheDocument()
    expect(screen.getByText('summarization')).toBeInTheDocument()
    expect(screen.getByText(NOTE)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '모델 호출 제한 추가' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'summarization 추가' })).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'summarization 제거' }))

    expect(screen.getByText('현재 선택 (1)')).toBeInTheDocument()
    expect(screen.queryByText('summarization')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'summarization 추가' })).not.toBeInTheDocument()
  })

  it('is not counted or shown in the dialog before the catalog loads', () => {
    const { rerender } = render(<Dialog />)

    expect(screen.getByText('현재 선택 (0)')).toBeInTheDocument()
    expect(screen.queryByText('summarization')).not.toBeInTheDocument()

    catalog.data = CATALOG
    rerender(<Dialog />)

    expect(screen.getByText('현재 선택 (2)')).toBeInTheDocument()
    expect(screen.getByText(NOTE)).toBeInTheDocument()
  })

  it('is a node row with the short note that can be removed', async () => {
    const user = userEvent.setup()
    render(<Node provided={CATALOG} />)

    const row = rowOf('summarization')
    expect(row).toHaveTextContent('목록에 없음')
    expect(screen.getByText('도구 재시도')).toBeInTheDocument()

    await user.click(within(row).getByRole('button', { name: '미들웨어 제거' }))

    expect(screen.queryByText('summarization')).not.toBeInTheDocument()
    expect(screen.getByText('도구 재시도')).toBeInTheDocument()
  })

  it('is not a node row before the catalog loads, nor in the dialog the node opens', async () => {
    const user = userEvent.setup()
    render(<Node />)

    expect(screen.getByText('Middlewares')).toBeInTheDocument()
    expect(screen.queryByText('summarization')).not.toBeInTheDocument()

    // With no rows, the node's only button is its add button.
    await user.click(screen.getByRole('button'))

    expect(screen.getByText('현재 선택 (0)')).toBeInTheDocument()
    expect(screen.queryByText('summarization')).not.toBeInTheDocument()
  })

  it('waits on the canvas until the page has the catalog', () => {
    const { rerender } = render(<Canvas />)

    expect(screen.getByText('Middlewares')).toBeInTheDocument()
    expect(screen.queryByText('summarization')).not.toBeInTheDocument()

    rerender(<Canvas middlewares={CATALOG} />)

    expect(rowOf('summarization')).toHaveTextContent('목록에 없음')
    expect(screen.getByText('도구 재시도')).toBeInTheDocument()
  })

  it('is a settings form row whose removal drops it from the save payload', async () => {
    catalog.data = CATALOG
    const user = userEvent.setup()
    const onSave = vi.fn<(request: AgentUpdateRequest) => void>()
    render(<SettingsForm onSave={onSave} />)

    expect(rowOf('summarization')).toHaveTextContent('목록에 없음')
    await user.click(screen.getByRole('button', { name: 'save' }))
    expect(onSave.mock.lastCall?.[0].middleware_configs).toEqual([
      { type: 'tool_retry', params: { max_retries: 3 } },
      { type: 'summarization', params: { trigger: ['tokens', 4000] } },
    ])

    await user.click(screen.getByRole('button', { name: '제거 summarization' }))
    await user.click(screen.getByRole('button', { name: 'save' }))

    expect(screen.queryByText('summarization')).not.toBeInTheDocument()
    expect(onSave.mock.lastCall?.[0].middleware_configs).toEqual([
      { type: 'tool_retry', params: { max_retries: 3 } },
    ])
  })

  it('is not a settings form row before the catalog loads', () => {
    render(<SettingsForm onSave={() => {}} />)

    expect(screen.queryByText('summarization')).not.toBeInTheDocument()
    expect(screen.queryByText('목록에 없음')).not.toBeInTheDocument()
  })
})

describe('an agent whose only saved middleware type the catalog does not list', () => {
  it('is not an empty dialog until that type is removed', async () => {
    const user = userEvent.setup()
    render(<Dialog provided={CATALOG} saved={['summarization']} />)

    expect(screen.getByText('현재 선택 (1)')).toBeInTheDocument()
    expect(screen.getByText(NOTE)).toBeInTheDocument()
    expect(screen.queryByText('선택된 미들웨어가 없습니다.')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'summarization 제거' }))

    expect(screen.getByText('현재 선택 (0)')).toBeInTheDocument()
    expect(screen.getByText('선택된 미들웨어가 없습니다.')).toBeInTheDocument()
  })

  it('is not an empty node until that type is removed', async () => {
    const user = userEvent.setup()
    render(<Node provided={CATALOG} saved={['summarization']} />)

    expect(rowOf('summarization')).toHaveTextContent('목록에 없음')
    expect(screen.queryByText(NONE_CONNECTED)).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '미들웨어 제거' }))

    expect(screen.queryByText('summarization')).not.toBeInTheDocument()
    expect(screen.getByText(NONE_CONNECTED)).toBeInTheDocument()
  })

  it('is not an empty settings form box until that type is removed, which saves none', async () => {
    catalog.data = CATALOG
    const user = userEvent.setup()
    const onSave = vi.fn<(request: AgentUpdateRequest) => void>()
    render(<SettingsForm agent={ONLY_UNLISTED} onSave={onSave} />)

    expect(rowOf('summarization')).toHaveTextContent('목록에 없음')
    expect(screen.queryByText(NONE_CONNECTED)).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '제거 summarization' }))
    await user.click(screen.getByRole('button', { name: 'save' }))

    expect(screen.getByText(NONE_CONNECTED)).toBeInTheDocument()
    expect(onSave.mock.lastCall?.[0].middleware_configs).toEqual([])
  })
})

// The editors list the saved types only once there is a catalog. Without one, a failed
// request says so with a retry, and no saved type is listed as missing with a remove button.
describe('the middleware catalog while it loads, after it failed, and once loaded', () => {
  it('in the dialog', async () => {
    const user = userEvent.setup()
    const { rerender } = render(<Dialog />)

    expect(skeletonCount()).toBeGreaterThan(0)
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()

    catalog.isError = true
    rerender(<Dialog />)

    const alert = screen.getByRole('alert')
    expect(alert).toHaveTextContent(LOAD_FAILED)
    expect(skeletonCount()).toBe(0)
    expect(screen.queryByText('summarization')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /제거/ })).not.toBeInTheDocument()
    await user.click(within(alert).getByRole('button', { name: '다시 시도' }))
    expect(catalog.refetch).toHaveBeenCalledTimes(1)

    catalog.data = CATALOG
    catalog.isError = false
    rerender(<Dialog />)

    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.getByText('현재 선택 (2)')).toBeInTheDocument()

    // A later refetch that fails keeps the catalog the query still holds.
    catalog.isError = true
    rerender(<Dialog />)

    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.getByText('현재 선택 (2)')).toBeInTheDocument()
  })

  it('in the canvas node', async () => {
    const user = userEvent.setup()
    const { rerender } = render(<Node />)

    expect(skeletonCount()).toBe(1)
    expect(screen.queryByText(NONE_CONNECTED)).not.toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()

    catalog.isError = true
    rerender(<Node />)

    const alert = screen.getByRole('alert')
    expect(alert).toHaveTextContent(LOAD_FAILED)
    expect(skeletonCount()).toBe(0)
    expect(screen.queryByText(NONE_CONNECTED)).not.toBeInTheDocument()
    expect(screen.queryByText('summarization')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '미들웨어 제거' })).not.toBeInTheDocument()
    await user.click(within(alert).getByRole('button', { name: '다시 시도' }))
    expect(catalog.refetch).toHaveBeenCalledTimes(1)

    // The page passes the catalog down once its query has it.
    catalog.data = CATALOG
    catalog.isError = false
    rerender(<Node provided={CATALOG} />)

    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(rowOf('summarization')).toHaveTextContent('목록에 없음')
    expect(screen.getByText('도구 재시도')).toBeInTheDocument()

    // A later refetch that fails keeps the catalog the page already passed down.
    catalog.isError = true
    rerender(<Node provided={CATALOG} />)

    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(rowOf('summarization')).toHaveTextContent('목록에 없음')
  })

  it('in the settings form box', async () => {
    const user = userEvent.setup()
    const { rerender } = render(<SettingsForm onSave={() => {}} />)

    // The tools box beside it already has its lists: the one skeleton is the middleware box's.
    expect(skeletonCount()).toBe(1)
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()

    catalog.isError = true
    rerender(<SettingsForm onSave={() => {}} />)

    const alert = screen.getByRole('alert')
    expect(alert).toHaveTextContent(LOAD_FAILED)
    expect(skeletonCount()).toBe(0)
    expect(screen.queryByText(NONE_CONNECTED)).not.toBeInTheDocument()
    expect(screen.queryByText('summarization')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '제거 summarization' })).not.toBeInTheDocument()
    await user.click(within(alert).getByRole('button', { name: '다시 시도' }))
    expect(catalog.refetch).toHaveBeenCalledTimes(1)

    catalog.data = CATALOG
    catalog.isError = false
    rerender(<SettingsForm onSave={() => {}} />)

    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(rowOf('summarization')).toHaveTextContent('목록에 없음')
    expect(screen.getByText('도구 재시도')).toBeInTheDocument()

    // A later refetch that fails keeps the catalog the query still holds.
    catalog.isError = true
    rerender(<SettingsForm onSave={() => {}} />)

    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(rowOf('summarization')).toHaveTextContent('목록에 없음')
  })

  it('after it failed, on the canvas the settings pages render', async () => {
    catalog.isError = true
    const user = userEvent.setup()
    render(<Canvas />)

    const alert = screen.getByRole('alert')
    expect(alert).toHaveTextContent(LOAD_FAILED)
    expect(screen.queryByText('summarization')).not.toBeInTheDocument()
    await user.click(within(alert).getByRole('button', { name: '다시 시도' }))
    expect(catalog.refetch).toHaveBeenCalledTimes(1)
  })
})
