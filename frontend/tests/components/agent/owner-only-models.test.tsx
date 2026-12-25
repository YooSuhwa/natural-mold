import { ReactFlowProvider, type NodeProps } from '@xyflow/react'
import userEvent from '@testing-library/user-event'

import { ModelDialog } from '@/app/agents/[agentId]/settings/_components/dialogs/model-dialog'
import { AgentAccessProvider, agentAccessOf } from '@/components/agent/agent-access-context'
import { AgentNode } from '@/components/agent/visual-settings/nodes/agent-node'
import { agentsApi } from '@/lib/api/agents'
import { modelsApi } from '@/lib/api/models'
import type { Model } from '@/lib/types'
import { mockModelList } from '../../mocks/fixtures'
import { render, screen, waitFor, within } from '../../test-utils'

const REASON = '소유자만 고를 수 있어요'
const names = {
  now: '지금 모델',
  fits: '맞는 모델',
  refused: '다른 곳 모델',
  spare: '예비로만 막힌 모델',
}
const models = Object.entries(names).map(([id, display_name]) => ({
  ...mockModelList[0],
  id,
  display_name,
  is_default: false,
})) as Model[]
const access = (own: boolean) =>
  agentAccessOf({
    id: 'agent-1',
    model: { id: 'now', display_name: names.now },
    my_permissions: ['can_run', 'can_view_config', 'can_edit'],
    owner_only_settings: own ? [] : ['model_connection'],
  } as never)

const onFallbacks = vi.fn()
const onModel = vi.fn()

function dialog(fallbackIds: string[] = [], own = false) {
  const noop = () => {}
  return render(
    <AgentAccessProvider access={access(own)}>
      <ModelDialog
        open
        onOpenChange={noop}
        modelId="now"
        onModelIdChange={onModel}
        temperature={0.7}
        onTemperatureChange={noop}
        topP={1}
        onTopPChange={noop}
        maxTokens={4096}
        onMaxTokensChange={noop}
        highReasoning={false}
        onHighReasoningChange={noop}
        onReset={noop}
        fallbackIds={fallbackIds}
        onFallbackIdsChange={onFallbacks}
      />
    </AgentAccessProvider>,
  )
}

const option = (name: string) => screen.getByRole('option', { name: new RegExp(name) })
const expectRefused = (name: string) => {
  expect(option(name)).toHaveAttribute('aria-disabled', 'true')
  expect(option(name)).toHaveTextContent(REASON)
}
const expectOpen = (name: string) => {
  expect(option(name)).not.toHaveAttribute('aria-disabled', 'true')
  expect(option(name)).not.toHaveTextContent(REASON)
}

describe('models only the owner of a shared agent can choose', () => {
  beforeEach(() => {
    onFallbacks.mockReset()
    onModel.mockReset()
    vi.spyOn(modelsApi, 'list').mockResolvedValue(models)
    vi.spyOn(agentsApi, 'ownerOnlyModels').mockResolvedValue({
      model_ids: ['refused', 'spare'],
      fallback_ids: ['fits', 'spare'],
    })
  })
  afterEach(() => vi.restoreAllMocks())

  it('cannot be picked as the model, and says why', async () => {
    const user = userEvent.setup()
    dialog()
    const [picker] = await screen.findAllByRole('combobox')
    await waitFor(() => expect(picker).toHaveTextContent(names.now))
    await user.click(picker)
    await waitFor(() => expectRefused(names.refused))
    expectOpen(names.now)
    expectOpen(names.fits)
    await user.click(option(names.fits))
    expect(onModel).toHaveBeenCalledWith('fits')
  })

  it('are passed over when a fallback model is added, and cannot be picked there', async () => {
    const user = userEvent.setup()
    dialog(['refused'])
    const row = await screen.findByTestId('fallback-row-0')
    await waitFor(() => expect(row).toHaveTextContent(names.refused))
    await user.click(within(row).getByRole('combobox'))
    await waitFor(() => expectRefused(names.fits))
    expectRefused(names.spare)
    expectOpen(names.refused)
    await user.keyboard('{Escape}')
    expect(screen.getByTestId('fallback-add-button')).toBeDisabled()
    expect(screen.getByText(/남은 모델은 소유자만 고를 수 있어서/)).toBeInTheDocument()
  })

  it('adds the first fallback model a save accepts', async () => {
    const user = userEvent.setup()
    dialog()
    const add = await screen.findByTestId('fallback-add-button')
    await waitFor(() => expect(add).toBeEnabled())
    await user.click(add)
    await waitFor(() => expect(onFallbacks).toHaveBeenCalledWith(['refused']))
  })

  it('cannot be picked in the visual settings', async () => {
    const user = userEvent.setup()
    const settings = {
      name: '주간 보고',
      description: '',
      modelId: 'now',
      systemPrompt: '',
      temperature: 0.7,
      topP: 1,
      maxTokens: 4096,
      highReasoning: false,
    }
    const data = { ...settings, modelName: names.now, models, onFinishEditing: vi.fn() }
    render(
      <AgentAccessProvider access={access(false)}>
        <ReactFlowProvider>
          <AgentNode {...({ data } as unknown as NodeProps & { data: typeof data })} />
        </ReactFlowProvider>
      </AgentAccessProvider>,
    )
    await user.click(screen.getByRole('button'))
    const pick = (name: string) => screen.getByRole('button', { name: new RegExp(name) })
    await waitFor(() => expect(pick(names.refused)).toBeDisabled())
    expect(pick(names.refused)).toHaveTextContent(REASON)
    expect(pick(names.fits)).toBeEnabled()
  })

  it('are not asked about for the owner', async () => {
    const user = userEvent.setup()
    dialog([], true)
    const [picker] = await screen.findAllByRole('combobox')
    await waitFor(() => expect(picker).toHaveTextContent(names.now))
    await user.click(picker)
    await waitFor(() => expectOpen(names.refused))
    expect(agentsApi.ownerOnlyModels).not.toHaveBeenCalled()
  })

  it('stay open to pick when the answer cannot be read', async () => {
    const user = userEvent.setup()
    vi.mocked(agentsApi.ownerOnlyModels).mockRejectedValue(new Error('offline'))
    dialog()
    const [picker] = await screen.findAllByRole('combobox')
    await waitFor(() => expect(picker).toHaveTextContent(names.now))
    await user.click(picker)
    await waitFor(() => expectOpen(names.refused))
  })
})
