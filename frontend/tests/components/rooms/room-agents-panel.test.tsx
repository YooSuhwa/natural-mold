import { RoomAgentsPanel } from '@/features/rooms/components/room-agents-panel'
import type { RoomAgentParticipant } from '@/lib/types/room'
import { render, screen, userEvent, within } from '../../test-utils'

const hooks = vi.hoisted(() => ({
  candidates: vi.fn(),
  invite: vi.fn(),
  update: vi.fn(),
  remove: vi.fn(),
}))

vi.mock('@/lib/hooks/use-rooms', () => ({
  useRoomAgentCandidates: hooks.candidates,
  useInviteRoomAgent: () => ({ mutate: hooks.invite, isPending: false }),
  useUpdateRoomAgent: () => ({ mutate: hooks.update, isPending: false }),
  useRemoveRoomAgent: () => ({ mutate: hooks.remove, isPending: false, reset: vi.fn() }),
}))

const agent: RoomAgentParticipant = {
  agent_id: 'agent-one',
  display_name: '자료 담당',
  role: 'researcher',
  availability: 'available',
}
const eligibleAgent = { agent_id: 'agent-two', display_name: '원고 담당' }
const panel = (canManage: boolean) => (
  <RoomAgentsPanel roomId="room-one" agents={[agent]} canManage={canManage} />
)

describe('RoomAgentsPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    hooks.candidates.mockReturnValue({ data: { items: [eligibleAgent] }, isPending: false })
  })

  it('shows the room role without management controls or a candidate lookup for a reader', () => {
    render(panel(false))
    expect(screen.getByText('자료 담당')).toBeVisible()
    expect(screen.getByText('조사')).toBeVisible()
    expect(screen.queryByRole('button', { name: '에이전트 초대' })).not.toBeInTheDocument()
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /제거/ })).not.toBeInTheDocument()
    expect(hooks.candidates).not.toHaveBeenCalled()
  })

  it('shows an unavailable agent’s role as read-only and allows a manager to remove it', async () => {
    const unavailable: RoomAgentParticipant = { ...agent, availability: 'unavailable' }
    render(<RoomAgentsPanel roomId="room-one" agents={[unavailable]} canManage />)
    const row = within(screen.getByRole('listitem'))
    expect(row.getByText('사용 불가')).toBeVisible()
    expect(row.getByText('조사')).toBeVisible()
    expect(row.queryByRole('combobox')).not.toBeInTheDocument()
    await userEvent.click(row.getByRole('button', { name: '자료 담당 룸에서 제거' }))
    const confirmation = within(await screen.findByRole('alertdialog'))
    await userEvent.click(confirmation.getByRole('button', { name: '제거' }))
    expect(hooks.remove.mock.calls.map(([id]) => id)).toEqual(['agent-one'])
    expect(hooks.update).not.toHaveBeenCalled()
  })

  it('invites the selected eligible agent by ID with the chosen room role', async () => {
    render(panel(true))
    expect(hooks.candidates).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: '에이전트 초대' }))
    const dialog = within(await screen.findByRole('dialog', { name: '에이전트 초대' }))
    expect(dialog.getByRole('button', { name: '초대' })).toBeDisabled()
    expect(dialog.getAllByRole('radio')).toHaveLength(1)
    await userEvent.click(dialog.getByRole('radio', { name: '원고 담당' }))
    await userEvent.click(dialog.getByRole('combobox', { name: '룸 역할' }))
    await userEvent.click(await screen.findByRole('option', { name: '작성' }))
    await userEvent.click(dialog.getByRole('button', { name: '초대' }))
    expect(hooks.invite.mock.calls.map(([input]) => input)).toEqual([
      { agent_id: 'agent-two', role: 'writer' },
    ])
  })

  it('clears the candidate selection when a new search returns no eligible agent', async () => {
    hooks.candidates.mockImplementation((_roomId: string, search: string) => ({
      data: { items: search ? [] : [eligibleAgent] },
      isPending: false,
    }))
    render(panel(true))
    await userEvent.click(screen.getByRole('button', { name: '에이전트 초대' }))
    const dialog = within(await screen.findByRole('dialog', { name: '에이전트 초대' }))
    await userEvent.click(dialog.getByRole('radio', { name: '원고 담당' }))
    const submit = dialog.getByRole('button', { name: '초대' })
    expect(submit).toBeEnabled()
    await userEvent.type(dialog.getByLabelText('초대할 에이전트 검색'), '다른 담당')
    expect(hooks.candidates).toHaveBeenCalledWith('room-one', '다른 담당')
    expect(dialog.queryByRole('radio')).not.toBeInTheDocument()
    expect(submit).toBeDisabled()
    expect(hooks.invite).not.toHaveBeenCalled()
  })

  it('updates the existing agent room role independently of agent access', async () => {
    render(panel(true))
    await userEvent.click(screen.getByRole('combobox', { name: '자료 담당의 룸 역할' }))
    await userEvent.click(await screen.findByRole('option', { name: '검토' }))
    expect(hooks.update.mock.calls.map(([input]) => input)).toEqual([
      { agent_id: 'agent-one', role: 'reviewer' },
    ])
    expect(hooks.invite).not.toHaveBeenCalled()
    expect(hooks.remove).not.toHaveBeenCalled()
  })

  it('disables an earlier selection and offers a retry after the candidate request fails', async () => {
    const { rerender } = render(panel(true))
    await userEvent.click(screen.getByRole('button', { name: '에이전트 초대' }))
    const dialog = within(await screen.findByRole('dialog', { name: '에이전트 초대' }))
    await userEvent.click(dialog.getByRole('radio', { name: '원고 담당' }))
    expect(dialog.getByRole('button', { name: '초대' })).toBeEnabled()
    const retry = vi.fn()
    hooks.candidates.mockReturnValue({
      data: { items: [eligibleAgent] },
      isError: true,
      error: new Error('candidate request failed'),
      refetch: retry,
    })
    rerender(panel(true))
    expect(dialog.queryByRole('radio')).not.toBeInTheDocument()
    expect(dialog.getByRole('button', { name: '초대' })).toBeDisabled()
    await userEvent.click(
      within(dialog.getByRole('alert')).getByRole('button', { name: '다시 시도' }),
    )
    expect(retry).toHaveBeenCalledOnce()
    expect(hooks.invite).not.toHaveBeenCalled()
  })

  it('confirms the selected agent ID before removing one of two agents with the same name', async () => {
    const sameName = { ...agent, agent_id: 'agent-two' }
    render(<RoomAgentsPanel roomId="room-one" agents={[agent, sameName]} canManage />)
    await userEvent.click(screen.getByRole('button', { name: '자료 담당 (agent-two) 룸에서 제거' }))
    const confirmation = within(await screen.findByRole('alertdialog'))
    expect(confirmation.getByText('에이전트를 룸에서 제거할까요?')).toBeVisible()
    expect(confirmation.getByText(/자료 담당 \(agent-two\)/)).toBeVisible()
    expect(hooks.remove).not.toHaveBeenCalled()
    await userEvent.click(confirmation.getByRole('button', { name: '제거' }))
    expect(hooks.remove.mock.calls.map(([id]) => id)).toEqual(['agent-two'])
  })

  it('closes the candidate picker and clears its selection when management access ends', async () => {
    const { rerender } = render(panel(true))
    await userEvent.click(screen.getByRole('button', { name: '에이전트 초대' }))
    await userEvent.click(await screen.findByRole('radio', { name: '원고 담당' }))
    rerender(panel(false))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '초대' })).not.toBeInTheDocument()
    rerender(panel(true))
    await userEvent.click(screen.getByRole('button', { name: '에이전트 초대' }))
    expect(await screen.findByRole('radio', { name: '원고 담당' })).not.toBeChecked()
    expect(screen.getByRole('button', { name: '초대' })).toBeDisabled()
  })
})
