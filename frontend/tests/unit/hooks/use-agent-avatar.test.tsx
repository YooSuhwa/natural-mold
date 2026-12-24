import { act, renderHook, waitFor } from '@testing-library/react'
import { focusManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import type { AppearanceRecord } from '@moldy/moldy-character/appearance'
import {
  buildAgentSettingsDraftFromAgent,
  buildAgentUpdateRequest,
  rebaseAgentUpdate,
  type AgentSettingsDraft,
} from '@/app/agents/[agentId]/settings/_lib/agent-settings-draft'
import {
  useAgent,
  useAgentAppearance,
  useAgents,
  useAgentSummaries,
  useSaveAgentAvatar,
  useUpdateAgent,
} from '@/lib/hooks/use-agents'
import { agentQueryKeys } from '@/lib/query-keys/agents'
import { conversationQueryKeys } from '@/lib/query-keys/conversations'
import type { Agent } from '@/lib/types'
import { AVATAR_AGENT_ID, etagOf, stamp, startAvatarServer } from '../../mocks/agent-avatar-server'

const AGENT_ID = AVATAR_AGENT_ID

function startServer() {
  return startAvatarServer({ version: 3, imageVersion: 3 })
}

function setup() {
  const qc = new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: Infinity },
      mutations: { retry: false },
    },
  })
  function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  }
  return { qc, Wrapper }
}

function currentEtag(qc: QueryClient) {
  const etag = qc.getQueryData<AppearanceRecord>(agentQueryKeys.appearance(AGENT_ID))?.image_etag
  if (!etag) throw new Error('missing image ETag')
  return etag
}

function detailOf(qc: QueryClient) {
  const agent = qc.getQueryData<Agent>(agentQueryKeys.detail(AGENT_ID))
  if (!agent) throw new Error('missing agent detail')
  return agent
}

const png = () => new Blob([new Uint8Array([137, 80, 78, 71])], { type: 'image/png' })

function settingsRequest(agent: Agent, edit: Partial<AgentSettingsDraft>) {
  return buildAgentUpdateRequest({ ...buildAgentSettingsDraftFromAgent(agent), ...edit })
}

async function seed(qc: QueryClient, agent: Agent) {
  qc.setQueryData(agentQueryKeys.detail(AGENT_ID), agent)
  qc.setQueryData(agentQueryKeys.all, [agent])
  qc.setQueryData(agentQueryKeys.summary, [])
}

describe('useSaveAgentAvatar', () => {
  it('keeps the detail version usable for the next settings save', async () => {
    const { state, agent } = startServer()
    const { qc, Wrapper } = setup()
    await seed(qc, agent())
    const { result } = renderHook(
      () => ({
        detail: useAgent(AGENT_ID),
        list: useAgents(),
        summary: useAgentSummaries(),
        appearance: useAgentAppearance(AGENT_ID),
        avatar: useSaveAgentAvatar(AGENT_ID),
      }),
      { wrapper: Wrapper },
    )
    await waitFor(() => expect(result.current.appearance.data?.image_etag).toBeTruthy())
    await waitFor(() => expect(result.current.list.isFetching).toBe(false))
    await waitFor(() => expect(result.current.summary.isFetching).toBe(false))
    const reads = { list: state.listReads, summary: state.summaryReads }
    const etag = currentEtag(qc)
    await act(() =>
      result.current.avatar.mutateAsync({
        image: png(),
        appearanceVersion: 3,
        captureVersion: 1,
        imageEtag: etag,
      }),
    )
    const detail = detailOf(qc)
    expect(detail.updated_at).toBe(state.updatedAt)
    expect(detail.image_url).toContain(`v=${state.clock}`)
    expect(qc.getQueryData<AppearanceRecord>(agentQueryKeys.appearance(AGENT_ID))?.image_etag).toBe(
      etagOf(state.updatedAt),
    )
    await waitFor(() => expect(state.listReads).toBe(reads.list + 1))
    await waitFor(() => expect(state.summaryReads).toBe(reads.summary + 1))
    expect(state.detailReads).toBe(0)

    const { result: update } = renderHook(() => useUpdateAgent(AGENT_ID, detail), {
      wrapper: Wrapper,
    })
    await act(() => update.current.mutateAsync({ name: 'Renamed' }))
    expect(state.uploads).toHaveLength(1)
  })

  it('refreshes the recent chats so their agent picture follows the upload', async () => {
    const { agent } = startServer()
    const { qc, Wrapper } = setup()
    await seed(qc, agent())
    const recent = [...conversationQueryKeys.pageRoot, { limit: 30, sort: 'updated' }]
    const unrelated = ['conversations', 'unrelated-id', 'messages']
    qc.setQueryData(recent, { pages: [{ items: [{ agent: agent() }] }], pageParams: [null] })
    qc.setQueryData(unrelated, [])
    const { result } = renderHook(
      () => ({ appearance: useAgentAppearance(AGENT_ID), avatar: useSaveAgentAvatar(AGENT_ID) }),
      { wrapper: Wrapper },
    )
    await waitFor(() => expect(result.current.appearance.data?.image_etag).toBeTruthy())
    expect(qc.getQueryState(recent)?.isInvalidated).toBe(false)
    await act(() =>
      result.current.avatar.mutateAsync({
        image: png(),
        appearanceVersion: 3,
        captureVersion: 1,
        imageEtag: currentEtag(qc),
      }),
    )
    expect(qc.getQueryState(recent)?.isInvalidated).toBe(true)
    expect(qc.getQueryState(unrelated)?.isInvalidated).toBe(false)
  })

  async function saveDuringUpload(loseAnswer = false) {
    const { state, bump, agent } = startServer()
    state.loseUploadResponse = loseAnswer
    const { qc, Wrapper } = setup()
    await seed(qc, agent())
    let answerUpload = () => {}
    state.uploadAnswer = new Promise((resolve) => (answerUpload = resolve))
    const { result } = renderHook(
      () => {
        const detail = useAgent(AGENT_ID)
        return {
          detail,
          appearance: useAgentAppearance(AGENT_ID),
          avatar: useSaveAgentAvatar(AGENT_ID),
          update: useUpdateAgent(AGENT_ID, detail.data, rebaseAgentUpdate),
        }
      },
      { wrapper: Wrapper },
    )
    await waitFor(() => expect(result.current.appearance.data?.image_etag).toBeTruthy())
    act(() =>
      result.current.avatar.mutate({
        image: png(),
        appearanceVersion: 3,
        captureVersion: 1,
        imageEtag: currentEtag(qc),
      }),
    )
    await waitFor(() => expect(state.uploads).toHaveLength(1))
    let save!: Promise<Agent>
    act(() => {
      save = result.current.update.mutateAsync({ name: 'Renamed' })
    })
    return { state, qc, bump, result, save, answerUpload }
  }

  it.each([
    ['open', true],
    ['hidden', false],
  ])('saves settings during an upload while the tab is %s', async (_label, focused) => {
    const { state, save, answerUpload } = await saveDuringUpload()
    focusManager.setFocused(focused)
    onTestFinished(() => focusManager.setFocused(undefined))
    answerUpload()
    await waitFor(() => expect(state.updatedAt).toBe(stamp(3)))
    await act(() => save)
  })

  it('saves settings during an upload whose answer is lost', async () => {
    const { state, save, answerUpload } = await saveDuringUpload(true)
    answerUpload()
    await act(() => save)
    expect(state.updatedAt).toBe(stamp(3))
  })

  it.each([
    ['arrives', false],
    ['is lost', true],
  ])(
    "refuses settings that somebody else's change overtook during an upload whose answer %s",
    async (_label, lost) => {
      const { state, qc, bump, result, save, answerUpload } = await saveDuringUpload(lost)
      const refused = expect(save).rejects.toMatchObject({ status: 409 })
      state.settings = { system_prompt: "Somebody else's prompt" }
      bump()
      await act(() => qc.refetchQueries({ queryKey: agentQueryKeys.detail(AGENT_ID) }))
      await waitFor(() => expect(result.current.detail.data?.updated_at).toBe(stamp(3)))
      answerUpload()
      await act(() => refused)
    },
  )

  it('saves settings once the connection is back after an upload whose answer was lost', async () => {
    const { state, agent } = startServer()
    const { qc, Wrapper } = setup()
    await seed(qc, agent())
    state.loseUploadResponse = true
    state.detailUnreadable = true
    const { result } = renderHook(
      () => ({
        appearance: useAgentAppearance(AGENT_ID),
        avatar: useSaveAgentAvatar(AGENT_ID),
        update: useUpdateAgent(AGENT_ID, detailOf(qc), rebaseAgentUpdate),
      }),
      { wrapper: Wrapper },
    )
    await waitFor(() => expect(result.current.appearance.data?.image_etag).toBeTruthy())
    await act(() =>
      expect(
        result.current.avatar.mutateAsync({
          image: png(),
          appearanceVersion: 3,
          captureVersion: 1,
          imageEtag: currentEtag(qc),
        }),
      ).rejects.toThrow(),
    )
    expect(state.uploads).toHaveLength(1)

    state.detailUnreadable = false
    const request = settingsRequest(agent(), { selectedToolIds: new Set(['tool-1', 'tool-2']) })
    await act(() => result.current.update.mutateAsync(request))
    expect(state.updatedAt).toBe(stamp(3))
    expect(state.toolIds).toEqual(['tool-1', 'tool-2'])
  })

  describe('when somebody else attached a tool that this person cannot see', () => {
    async function save(edit: Partial<AgentSettingsDraft>) {
      const { state, bump, agent } = startServer()
      state.settings = { my_permissions: ['can_run', 'can_edit'] }
      const { qc, Wrapper } = setup()
      await seed(qc, agent())
      state.toolIds = ['tool-1', 'tool-of-somebody-else']
      bump()
      const { result } = renderHook(
        () => useUpdateAgent(AGENT_ID, detailOf(qc), rebaseAgentUpdate),
        { wrapper: Wrapper },
      )
      const saved = result.current.mutateAsync(settingsRequest(agent(), edit))
      return { state, saved }
    }

    it('saves another setting and keeps that tool', async () => {
      const { state, saved } = await save({ name: 'Renamed' })
      await act(() => saved)
      expect(state.toolIds).toEqual(['tool-1', 'tool-of-somebody-else'])
    })

    it('refuses to replace the tools', async () => {
      const { state, saved } = await save({ selectedToolIds: new Set(['tool-1', 'tool-2']) })
      await act(() => expect(saved).rejects.toMatchObject({ status: 409, code: 'stale_version' }))
      expect(state.toolIds).toEqual(['tool-1', 'tool-of-somebody-else'])
    })
  })

  it('leaves the detail version alone when another save landed first', async () => {
    const { state, bump, agent } = startServer()
    const { qc, Wrapper } = setup()
    await seed(qc, agent())
    const stale = state.updatedAt
    bump()
    const { result } = renderHook(
      () => ({
        detail: useAgent(AGENT_ID),
        list: useAgents(),
        appearance: useAgentAppearance(AGENT_ID),
        avatar: useSaveAgentAvatar(AGENT_ID),
      }),
      { wrapper: Wrapper },
    )
    await waitFor(() => expect(result.current.appearance.data?.image_etag).toBeTruthy())
    await act(() =>
      result.current.avatar.mutateAsync({
        image: png(),
        appearanceVersion: 3,
        captureVersion: 1,
        imageEtag: currentEtag(qc),
      }),
    )
    await waitFor(() => expect(result.current.list.isFetching).toBe(false))
    expect(state.detailReads).toBe(0)
    const detail = detailOf(qc)
    expect(detail.updated_at).toBe(stale)
    expect(detail.image_url).toContain(`v=${state.clock}`)
    const { result: update } = renderHook(() => useUpdateAgent(AGENT_ID, detail), {
      wrapper: Wrapper,
    })
    await expect(update.current.mutateAsync({ name: 'Renamed' })).rejects.toMatchObject({
      status: 409,
    })
  })

  it('keeps a newer image ETag that arrived while the upload was in flight', async () => {
    const { state, agent } = startServer()
    const { qc, Wrapper } = setup()
    await seed(qc, agent())
    const { result } = renderHook(
      () => ({
        appearance: useAgentAppearance(AGENT_ID),
        avatar: useSaveAgentAvatar(AGENT_ID),
      }),
      { wrapper: Wrapper },
    )
    await waitFor(() => expect(result.current.appearance.data?.image_etag).toBeTruthy())
    const sent = currentEtag(qc)
    const upload = result.current.avatar.mutateAsync({
      image: png(),
      appearanceVersion: 3,
      captureVersion: 1,
      imageEtag: sent,
    })
    qc.setQueryData<AppearanceRecord>(agentQueryKeys.appearance(AGENT_ID), (record) =>
      record ? { ...record, image_etag: '"newer"' } : record,
    )
    await act(() => upload)
    expect(state.uploads).toHaveLength(1)
    expect(qc.getQueryData<AppearanceRecord>(agentQueryKeys.appearance(AGENT_ID))?.image_etag).toBe(
      '"newer"',
    )
  })

  it('uploads twice in a row from the cache and conflicts after another tab changes the image', async () => {
    const { state, bump, agent } = startServer()
    const { qc, Wrapper } = setup()
    await seed(qc, agent())
    const { result } = renderHook(
      () => ({
        appearance: useAgentAppearance(AGENT_ID),
        avatar: useSaveAgentAvatar(AGENT_ID),
      }),
      { wrapper: Wrapper },
    )
    await waitFor(() => expect(result.current.appearance.data?.image_etag).toBeTruthy())
    const send = () =>
      result.current.avatar.mutateAsync({
        image: png(),
        appearanceVersion: 3,
        captureVersion: 1,
        imageEtag: currentEtag(qc),
      })
    await act(send)
    await act(send)
    expect(state.uploads).toHaveLength(2)
    expect(state.conflicts).toBe(0)
    bump()
    state.version = 4
    state.imageVersion = 4
    await act(async () => {
      await expect(send()).rejects.toMatchObject({ status: 409, code: 'stale_version' })
    })
    expect(state.uploads).toHaveLength(2)
    expect(state.conflicts).toBe(1)
  })

  it('refreshes the image ETag after a settings save so the next upload succeeds', async () => {
    const { state, agent } = startServer()
    const { qc, Wrapper } = setup()
    await seed(qc, agent())
    const { result } = renderHook(
      () => ({
        appearance: useAgentAppearance(AGENT_ID),
        avatar: useSaveAgentAvatar(AGENT_ID),
        update: useUpdateAgent(AGENT_ID, agent()),
      }),
      { wrapper: Wrapper },
    )
    await waitFor(() => expect(result.current.appearance.data?.image_etag).toBeTruthy())
    const before = state.appearanceReads
    await act(() => result.current.update.mutateAsync({ name: 'Renamed' }))
    await waitFor(() => expect(state.appearanceReads).toBeGreaterThan(before))
    await waitFor(() =>
      expect(result.current.appearance.data?.image_etag).toBe(etagOf(state.updatedAt)),
    )
    await act(() =>
      result.current.avatar.mutateAsync({
        image: png(),
        appearanceVersion: 3,
        captureVersion: 1,
        imageEtag: currentEtag(qc),
      }),
    )
    expect(state.uploads).toHaveLength(1)
  })

  it('treats a lost success response as done after reading the agent again', async () => {
    const { state, agent } = startServer()
    state.imageVersion = 2
    const { qc, Wrapper } = setup()
    await seed(qc, agent())
    state.loseUploadResponse = true
    const { result } = renderHook(
      () => ({
        appearance: useAgentAppearance(AGENT_ID),
        avatar: useSaveAgentAvatar(AGENT_ID),
      }),
      { wrapper: Wrapper },
    )
    await waitFor(() => expect(result.current.appearance.data?.image_etag).toBeTruthy())
    await act(() =>
      result.current.avatar.mutateAsync({
        image: png(),
        appearanceVersion: 3,
        captureVersion: 1,
        imageEtag: currentEtag(qc),
      }),
    )
    expect(state.uploads).toHaveLength(1)
    const detail = detailOf(qc)
    expect(detail.image_appearance_version).toBe(3)
    expect(detail.image_url).toContain(`v=${state.clock}`)
  })
})
