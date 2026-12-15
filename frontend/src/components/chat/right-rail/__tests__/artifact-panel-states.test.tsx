import { Provider, createStore } from 'jotai'
import { QueryClientProvider } from '@tanstack/react-query'
import { act } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  createTestQueryClient,
  render,
  screen,
  userEvent,
  waitFor,
} from '../../../../../tests/test-utils'
import * as artifactsApi from '@/lib/api/artifacts'
import { conversationsApi } from '@/lib/api/conversations'
import { ApiError } from '@/lib/api/errors'
import { conversationKeys } from '@/lib/hooks/use-conversations'
import { useConversationFiles } from '@/lib/hooks/use-conversation-files'
import { useRailArtifact } from '@/lib/hooks/use-rail-artifact'
import { chatArtifactsAtom } from '@/lib/stores/chat-artifacts'
import { ArtifactPanelContent } from '../artifact-panel-content'
import { artifact, fileItem } from './file-fixtures'

const cid = 'conversation-1'
const preview = { conversationId: cid, selectedArtifactId: 'artifact-1', view: 'preview' as const }
const hidden = 'private detail'
const report = artifact({ display_name: 'private.pdf' })
const attached = fileItem({ name: 'sensitive.png' })

function NearbyConsumers() {
  const selected = useRailArtifact(preview)
  const files = useConversationFiles(cid)
  return (
    <output data-testid="other-views">
      {selected?.display_name} {files.data?.[0]?.name}
    </output>
  )
}

function prepare() {
  const files = vi.spyOn(conversationsApi, 'files').mockResolvedValue([])
  const generated = vi.spyOn(artifactsApi, 'listConversationArtifacts').mockResolvedValue([])
  const cache = createTestQueryClient()
  cache.setDefaultOptions({ queries: { retryDelay: 0, retry: false } })
  const store = createStore()
  const mount = (includeOthers = false) =>
    render(
      <QueryClientProvider client={cache}>
        <Provider store={store}>
          <ArtifactPanelContent payload={{ conversationId: cid, view: 'list' }} />
          {includeOthers && <NearbyConsumers />}
        </Provider>
      </QueryClientProvider>,
    )
  return { files, generated, cache, store, mount }
}

afterEach(() => vi.restoreAllMocks())

describe('conversation file list', () => {
  it('waits for both sources before announcing an empty conversation', async () => {
    const { files, mount } = prepare()
    let done!: () => void
    files.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          done = () => resolve([])
        }),
    )
    mount()
    await waitFor(() => expect(files).toHaveBeenCalledOnce())
    expect(screen.getByRole('status')).toHaveTextContent('파일을 불러오는 중')
    expect(screen.queryByText('이 대화에 파일이 없습니다.')).toBeNull()
    await act(async () => done())
    expect(await screen.findByText('이 대화에 파일이 없습니다.')).toBeInTheDocument()
  })

  it.each(['files', 'generated'] as const)(
    'retries only the failed %s list while keeping readable results',
    async (failed) => {
      const { files, generated, mount } = prepare()
      files.mockResolvedValue([attached])
      generated.mockResolvedValue([report])
      const failedQuery = failed === 'files' ? files : generated
      failedQuery.mockRejectedValue(new ApiError(503, 'unavailable', hidden))
      mount()
      await screen.findByRole('alert')
      expect(screen.queryByText(hidden)).toBeNull()
      expect(screen.queryByText('이 대화에 파일이 없습니다.')).toBeNull()
      const ready = failed === 'files' ? generated : files
      expect(
        screen.getByText(failed === 'files' ? 'private.pdf' : 'sensitive.png'),
      ).toBeInTheDocument()
      const requests = failedQuery.mock.calls.length
      files.mockResolvedValue([attached])
      generated.mockResolvedValue([report])
      await userEvent.click(screen.getByRole('button', { name: '다시 시도' }))
      expect(await screen.findByText('이 대화의 파일 2개')).toBeInTheDocument()
      expect(failedQuery).toHaveBeenCalledTimes(requests + 1)
      expect(ready).toHaveBeenCalledOnce()
      expect(screen.queryByRole('alert')).toBeNull()
    },
  )

  it('reports a single problem if both sources fail and recovers without sending a chat', async () => {
    const { files, generated, mount } = prepare()
    const error = new TypeError(hidden)
    files.mockRejectedValue(error)
    generated.mockRejectedValue(error)
    mount()
    await screen.findByText('파일 목록을 불러오지 못했어요.')
    expect(screen.getAllByRole('alert')).toHaveLength(1)
    expect(screen.queryByText(hidden)).toBeNull()
    files.mockResolvedValue([attached])
    generated.mockResolvedValue([report])
    await userEvent.click(screen.getByRole('button', { name: '다시 시도' }))
    expect(await screen.findByText('이 대화의 파일 2개')).toBeInTheDocument()
    expect(files).toHaveBeenCalledTimes(3)
    expect(generated).toHaveBeenCalledTimes(3)
  })

  it('keeps access decisions scoped to the conversation', async () => {
    const { files, generated, cache, mount } = prepare()
    files.mockResolvedValue([attached])
    generated.mockResolvedValue([report])
    mount(true)
    await screen.findByText('이 대화의 파일 2개')
    await act(async () => {
      await cache.prefetchQuery({
        queryKey: conversationKeys.files('other'),
        queryFn: () => Promise.reject(new ApiError(403, 'permission_required', hidden)),
      })
    })
    expect(screen.getByTestId('other-views')).toHaveTextContent('private.pdf sensitive.png')
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('keeps a previously denied conversation hidden while the first authorized read is pending', async () => {
    const { files, generated, cache, mount } = prepare()
    files.mockRejectedValue(new ApiError(403, 'permission_required', hidden))
    generated.mockResolvedValue([report])
    mount(true)
    await screen.findByRole('alert')
    let finish!: () => void
    files.mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = () => resolve([attached])
        }),
    )
    const queryKey = conversationKeys.files(cid)
    await act(async () => {
      void cache.invalidateQueries({ queryKey })
    })
    await waitFor(() => expect(files).toHaveBeenCalledTimes(2))
    expect(screen.queryByText(/private\.pdf|sensitive\.png/)).toBeNull()
    expect(screen.getByTestId('other-views')).not.toHaveTextContent('private.pdf')
    await act(async () => finish())
    expect(await screen.findByText('이 대화의 파일 2개')).toBeInTheDocument()
  })

  it.each([401, 403, 404, 410])(
    'hides both cached lists on %i and restores them only after a fresh read',
    async (status) => {
      const { files, generated, cache, store, mount } = prepare()
      files.mockResolvedValue([attached])
      generated.mockResolvedValue([report])
      const denied = status === 401 || status === 404 ? generated : files
      const queryKey =
        denied === generated
          ? artifactsApi.artifactKeys.conversation(cid)
          : conversationKeys.files(cid)
      mount(true)
      await screen.findByText('이 대화의 파일 2개')
      expect(screen.getByTestId('other-views')).toHaveTextContent('private.pdf sensitive.png')
      const error = new ApiError(
        status,
        status === 403 ? 'permission_required' : 'not_found',
        hidden,
      )
      denied.mockRejectedValue(error)
      await act(async () => {
        await cache.invalidateQueries({ queryKey })
      })
      await screen.findByRole('alert')
      expect(screen.queryByText(/private\.pdf|sensitive\.png|private detail/)).toBeNull()
      expect(screen.queryByText('이 대화에 파일이 없습니다.')).toBeNull()
      expect(screen.queryByRole('button', { name: '다시 시도' })).toBeNull()
      expect(store.get(chatArtifactsAtom)[cid]?.items).toHaveLength(0)
      expect(denied).toHaveBeenCalledTimes(2)
      files.mockResolvedValue([attached])
      generated.mockResolvedValue([report])
      await act(async () => {
        await cache.invalidateQueries({ queryKey })
      })
      expect(await screen.findByText('이 대화의 파일 2개')).toBeInTheDocument()
      expect(screen.getByTestId('other-views')).toHaveTextContent('private.pdf sensitive.png')
    },
  )
})
