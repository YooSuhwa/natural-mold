import { it, expect, vi, afterEach } from 'vitest'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import { useSetAtom } from 'jotai'
import * as client from '@/lib/api/client'
import {
  chatRightRailAtom,
  toggleArtifactPreviewRailState,
  type ArtifactsPayload,
} from '@/lib/stores/chat-right-rail'
import { MoldyHome } from '../home'
const state = vi.hoisted(() => ({ org: crypto.randomUUID(), generation: 1 }))
vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: 'owner' } }) }))
vi.mock('@/lib/hooks/use-organizations', () => ({
  useActiveOrganization: () => ({ activeOrganization: { id: state.org } }),
}))
vi.mock('@/components/chat/right-rail/artifact-panel-content', () => ({
  ArtifactPanelContent: ({ payload }: { payload: ArtifactsPayload }) => (
    <p>
      {payload.conversationId}/{payload.selectedArtifactId ?? 'list'}
    </p>
  ),
}))
vi.mock('@/components/chat/moldy-chat', () => ({
  MoldyChat: ({ conversationId }: { conversationId: string }) => {
    const set = useSetAtom(chatRightRailAtom)
    return (
      <>
        <button
          onClick={() => set({ mode: 'artifacts', artifacts: { conversationId, view: 'list' } })}
        >
          files
        </button>
        <button
          onClick={() =>
            set((old) =>
              toggleArtifactPreviewRailState(old, { conversationId, artifactId: 'result' }),
            )
          }
        >
          card
        </button>
      </>
    )
  },
}))
afterEach(() => {
  vi.restoreAllMocks()
})
it('opens main files and preview for the execution only and drops stale selections', async () => {
  const user = userEvent.setup()
  const execution = crypto.randomUUID()
  const main = crypto.randomUUID()
  const api = vi.spyOn(client, 'apiFetch').mockImplementation(async () => ({
    status: 'ready',
    models: [{ id: 'model', display_name: 'scripted' }],
    main_generation: state.generation,
    main_conversation_id: main,
    execution_conversation_id: execution,
    context_revision: 2,
    checkpoint_id: null,
    agent_id: 'agent',
    capabilities: { main_context_v1: true, protected_text_actions: [] },
  }))
  const tree = render(<MoldyHome />)
  await user.click(await screen.findByText('files'))
  expect(await screen.findByText(execution + '/list')).toBeVisible()
  await user.click(screen.getByText('card'))
  expect(await screen.findByText(execution + '/result')).toBeVisible()
  await user.click(screen.getByText('card'))
  expect(screen.queryByText(execution + '/result')).toBeNull()
  await user.click(screen.getByText('card'))
  state.org = crypto.randomUUID()
  tree.rerender(<MoldyHome />)
  await waitFor(() => expect(api).toHaveBeenCalledTimes(2))
  await screen.findByText('card')
  expect(screen.queryByText(execution + '/result')).toBeNull()
})
