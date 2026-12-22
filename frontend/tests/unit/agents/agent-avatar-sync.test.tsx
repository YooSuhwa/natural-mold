import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { capture } from '@moldy/moldy-character'
import { defaultAppearance } from '@moldy/moldy-character/appearance'
import { useAgentAvatarSync } from '@/app/agents/[agentId]/settings/_hooks/use-agent-avatar-sync'
import { AVATAR_AGENT_ID, etagOf, startAvatarServer } from '../../mocks/agent-avatar-server'
import { createTestQueryClient } from '../../test-utils'

vi.mock('@moldy/moldy-character', () => ({ CAPTURE_VERSION: 1, capture: vi.fn() }))
vi.mock('@/lib/agents/avatar-capture', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/agents/avatar-capture')>()),
  supportsWebGL: () => true,
}))

const png = () => new Blob([new Uint8Array([137, 80, 78, 71])], { type: 'image/png' })
const image = { image_url: null, image_source: '3d' as const }

describe('useAgentAvatarSync', () => {
  it('takes queued photos one at a time so the newest save decides the notice', async () => {
    const shots: ((images: Blob[]) => void)[] = []
    vi.mocked(capture).mockImplementation(
      () => new Promise<Blob[]>((resolve) => shots.push(resolve)),
    )
    const { state } = startAvatarServer({ version: 7, imageVersion: 3 })
    const client = createTestQueryClient()
    const { result } = renderHook(() => useAgentAvatarSync(AVATAR_AGENT_ID, image, undefined), {
      wrapper: ({ children }: { children: ReactNode }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    })
    const outcomes: Promise<string>[] = []
    const save = async (version: number) => {
      const saved = {
        agent_id: AVATAR_AGENT_ID,
        version,
        appearance: defaultAppearance(AVATAR_AGENT_ID),
        can_edit: true,
        image_etag: etagOf(state.updatedAt),
      }
      await act(async () => {
        outcomes.push(result.current.sync(saved, { lookSaved: true }))
      })
    }
    const finish = async (index: number) => {
      await act(async () => {
        shots[index]([png()])
        await outcomes[index]
      })
    }

    await save(5)
    await waitFor(() => expect(shots).toHaveLength(1))
    await save(6)
    await save(7)
    expect(shots).toHaveLength(1)
    await finish(0)
    await waitFor(() => expect(shots).toHaveLength(2))
    await finish(1)
    expect(result.current.notice).toBeNull()
    await waitFor(() => expect(shots).toHaveLength(3))
    await finish(2)

    expect(await Promise.all(outcomes)).toEqual(['pending', 'pending', 'uploaded'])
    expect(state.imageVersion).toBe(7)
    expect(result.current.notice).toBe('synced')
    expect(result.current.busy).toBeNull()
  })
})
