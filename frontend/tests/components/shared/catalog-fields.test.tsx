import { render, screen, userEvent } from '../../test-utils'
import { HealthCell } from '@/app/settings/models/_components/model-catalog-cells'
import { ArtifactLibraryFilters } from '@/components/artifacts/artifact-library-filters'
import { mockAgent } from '../../mocks/fixtures'
import messages from '../../../messages/ko.json'

it('does not interpret a missing health check as the Unix epoch', () => {
  const format = vi.fn()
  render(
    <HealthCell
      entry={{
        target_id: 'm',
        target_kind: 'model',
        status: null,
        checked_at: null,
        latency_ms: null,
        error_message: null,
        error_kind: null,
      }}
      format={format}
    />,
  )
  expect(format).not.toHaveBeenCalled()
  expect(screen.getByText(messages.common.status.unknown)).toBeVisible()
})
it('shows filter labels, sending only the original identifier', async () => {
  const change = vi.fn()
  const other = vi.fn()
  const labels = messages.artifacts.filters
  const agent = {
    ...mockAgent,
    id: 'opaque-id',
    name: '보고서 도우미',
    tool_count: 0,
    model_display_name: null,
    fallback_count: 0,
  }
  const props = {
    q: '',
    onQChange: other,
    conversationId: '',
    onConversationIdChange: other,
    agentId: 'all',
    onAgentIdChange: change,
    kind: 'all',
    onKindChange: other,
    favorite: 'all',
    onFavoriteChange: other,
    agents: [agent],
  }
  const { rerender } = render(<ArtifactLibraryFilters {...props} />)
  const trigger = screen.getByRole('combobox', { name: labels.agent })
  expect(trigger).toHaveTextContent(labels.allAgents)
  expect(screen.getByRole('combobox', { name: labels.kind })).toHaveTextContent(labels.allKinds)
  expect(screen.getByRole('combobox', { name: labels.favorite })).toHaveTextContent(labels.allFiles)
  await userEvent.click(trigger)
  await userEvent.click(await screen.findByRole('option', { name: agent.name }))
  expect(change).toHaveBeenCalledWith(agent.id)
  rerender(<ArtifactLibraryFilters {...props} agentId={agent.id} kind="pdf" favorite="favorite" />)
  expect(trigger).toHaveTextContent(agent.name)
  expect(screen.getByRole('combobox', { name: labels.kind })).toHaveTextContent(
    messages.chat.rightRail.artifacts.kinds.pdf,
  )
  expect(screen.getByRole('combobox', { name: labels.favorite })).toHaveTextContent(
    labels.favoritesOnly,
  )
  await userEvent.click(trigger)
  await userEvent.click(await screen.findByRole('option', { name: labels.allAgents }))
  expect(change).toHaveBeenLastCalledWith('all')
})
