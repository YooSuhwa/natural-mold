import { useState } from 'react'
import { render, screen, userEvent } from '../../test-utils'
import type { Appearance } from '@moldy/moldy-character/appearance'
import { HiTLContext, type HiTLContextValue } from '@/lib/chat/hitl-context'

vi.mock('@moldy/moldy-character/catalog.generated', async (load) => ({
  ...(await load<typeof import('@moldy/moldy-character/catalog.generated')>()),
  INCOMPATIBLE: { 'head/crown': ['face/glasses'], 'face/glasses': ['head/crown'] },
}))
vi.mock('@/lib/agents/avatar-capture', () => ({
  supportsWebGL: () => false,
  captureAvatar: vi.fn(),
}))
vi.mock('@/lib/hooks/use-builder-avatar', () => ({
  useBuilderAvatarUpload: () => ({ mutateAsync: vi.fn() }),
}))
vi.mock('@/components/agent/agent-appearance-preview', () => ({
  AgentAppearancePreview: ({ label }: { label: string }) => <div role="img" aria-label={label} />,
}))

const { AppearanceEditorPanel } = await import('@/components/agent/appearance-editor-panel')
const { AvatarProposalToolUI } = await import('@/components/chat/tool-ui/avatar-proposal-ui')

const LOOK: Appearance = {
  tint: '#5b8def',
  shape: 'normal',
  top: 'none',
  head: 'beret',
  face: 'glasses',
  neck: 'none',
  hand: 'none',
}

const choices = (name: string) =>
  [...screen.getByRole<HTMLSelectElement>('combobox', { name }).options].map((option) => option.value)

function SettingsPanel() {
  const [look, setLook] = useState(LOOK)
  return <AppearanceEditorPanel appearance={look} onChange={(next) => next && setLook(next)} />
}

function builderCard() {
  const args = {
    phase: 6,
    session_id: '11111111-2222-4333-8444-555555555555',
    card_id: '9b0c1d2e-3f40-4a51-8b62-7c83d94ea5b6',
    proposal_revision: 1,
    appearance: LOOK,
    reason: '분석 일을 하니 안경을 골랐습니다.',
    hitl_interrupt_id: 'avatar-review',
    hitl_action_index: 0,
  }
  const hitl: HiTLContextValue = {
    canRespond: true,
    approvalGeneration: 'checkpoint-1',
    canRespondTo: (id?: string | null, index?: number) => id === 'avatar-review' && index === 0,
    onResumeDecisions: vi.fn(),
    registerDecision: vi.fn().mockResolvedValue(undefined),
  }
  return (
    <HiTLContext.Provider value={hitl}>
      <AvatarProposalToolUI
        type="tool-call"
        toolName="avatar_proposal"
        toolCallId="avatar-card"
        argsText={JSON.stringify(args)}
        args={args}
        status={{ type: 'requires-action', reason: 'interrupt' }}
        addResult={vi.fn()}
        respondToApproval={vi.fn()}
        resume={vi.fn()}
      />
    </HiTLContext.Provider>
  )
}

async function expectPairHidden(user: ReturnType<typeof userEvent.setup>) {
  expect(choices('모자')).not.toContain('crown')
  expect(choices('모자')).toContain('chef')
  await user.selectOptions(screen.getByRole('combobox', { name: '얼굴 소품' }), 'monocle')
  expect(choices('모자')).toContain('crown')
  await user.selectOptions(screen.getByRole('combobox', { name: '모자' }), 'crown')
  expect(choices('얼굴 소품')).not.toContain('glasses')
  expect(choices('얼굴 소품')).toContain('sunglasses')
}

describe('appearance pickers with items that cannot be worn together', () => {
  it('hides the other item of the pair in the settings appearance panel', async () => {
    render(<SettingsPanel />)
    await expectPairHidden(userEvent.setup())
  })

  it('hides the other item of the pair when editing the builder proposal by hand', async () => {
    const user = userEvent.setup()
    render(builderCard())
    await user.click(screen.getByRole('button', { name: '수정' }))
    await expectPairHidden(user)
  })
})
