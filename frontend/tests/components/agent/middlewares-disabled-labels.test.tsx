import { ReactFlowProvider } from '@xyflow/react'
import { describe, expect, it, vi } from 'vitest'

import { ToolsMiddlewaresGrid } from '@/app/agents/[agentId]/settings/_components/form-mode/tools-middlewares-grid'
import { MiddlewaresNode } from '@/components/agent/visual-settings/nodes/middlewares-node'
import type { MiddlewareRegistryItem } from '@/lib/types'

import { render, screen } from '../../test-utils'

const item = (type: string, display: string, extra: Partial<MiddlewareRegistryItem> = {}) => ({
  type,
  name: type,
  display_name: display,
  description: `${display} 설명`,
  category: 'safety',
  config_schema: {},
  provider_specific: null,
  ...extra,
})
const CATALOG: MiddlewareRegistryItem[] = [
  item('shell_tool', '쉘 명령어 실행', { disabled_reason: 'host_execution' }),
  item('tool_retry', '도구 재시도'),
]

vi.mock('@/lib/hooks/use-middlewares', () => ({ useMiddlewares: () => ({ data: CATALOG }) }))
vi.mock('@/lib/hooks/use-attachable-tools', () => ({ useAttachableTools: () => ({ data: [] }) }))
vi.mock('@/lib/hooks/use-skills', () => ({ useSkills: () => ({ data: [] }) }))
vi.mock('@/lib/hooks/use-mcp-servers', () => ({ useAllMcpTools: () => ({ data: [] }) }))

describe('a saved middleware that no longer runs', () => {
  it('is marked in the settings grid', () => {
    render(
      <ToolsMiddlewaresGrid
        selectedToolIds={new Set()}
        onToggleTool={() => {}}
        selectedMcpToolIds={new Set()}
        onToggleMcpTool={() => {}}
        selectedSkillIds={new Set()}
        onToggleSkill={() => {}}
        selectedMiddlewareTypes={new Set(['shell_tool', 'tool_retry'])}
        onToggleMiddleware={() => {}}
      />,
    )

    expect(screen.getByText('쉘 명령어 실행')).toBeInTheDocument()
    expect(screen.getAllByText('실행 안 됨')).toHaveLength(1)
  })

  it('is marked in the visual settings node', () => {
    render(
      <ReactFlowProvider>
        <MiddlewaresNode
          data={{
            allMiddlewares: CATALOG,
            selectedTypes: new Set(['shell_tool', 'tool_retry']),
            onToggleMiddleware: () => {},
          }}
        />
      </ReactFlowProvider>,
    )

    expect(screen.getAllByText('실행 안 됨')).toHaveLength(1)
    expect(screen.getByText('도구 재시도')).toBeInTheDocument()
  })
})
