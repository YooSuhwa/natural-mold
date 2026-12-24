import VisualSettingsPage from '@/app/agents/[agentId]/visual-settings/page'

vi.mock('next/navigation', () => ({
  redirect: vi.fn((url: string) => {
    throw new Error(`REDIRECT:${url}`)
  }),
}))

it('sends an old visual editor address to the agent settings', async () => {
  await expect(
    VisualSettingsPage({ params: Promise.resolve({ agentId: 'agent-1' }) }),
  ).rejects.toThrow('REDIRECT:/agents/agent-1/settings')
})
