import { QueryClientProvider } from '@tanstack/react-query'
import { act, waitFor } from '@testing-library/react'
import { artifactKeys } from '@/lib/api/artifacts'
import { Provider, createStore } from 'jotai'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createTestQueryClient, render, screen, userEvent } from '../../../../../tests/test-utils'
import { chatArtifactsAtom } from '@/lib/stores/chat-artifacts'
import { chatRightRailAtom } from '@/lib/stores/chat-right-rail'
import type { ArtifactSummary, FileItem } from '@/lib/types'
import { ArtifactPanelContent } from '../artifact-panel-content'

const { useConversationFilesMock } = vi.hoisted(() => ({
  useConversationFilesMock: vi.fn(() => ({ data: [] as FileItem[] })),
}))

vi.mock('@/lib/hooks/use-conversation-artifacts', () => ({
  useConversationArtifacts: () => ({ isLoading: false }),
}))

vi.mock('@/lib/hooks/use-conversation-files', () => ({
  useConversationFiles: () => useConversationFilesMock(),
}))

vi.mock('@/lib/hooks/use-artifact-library', () => ({
  useRecordArtifactOpened: () => ({ mutate: vi.fn() }),
  useSetArtifactFavorite: () => ({ mutate: vi.fn() }),
}))

vi.mock('@/components/chat/artifacts/artifact-preview', () => ({
  ArtifactPreview: ({ artifact }: { artifact: ArtifactSummary }) => (
    <div data-testid="artifact-preview">preview:{artifact.display_name}</div>
  ),
}))

function artifact(overrides: Partial<ArtifactSummary>): ArtifactSummary {
  return {
    id: 'artifact-1',
    agent_id: 'agent-1',
    conversation_id: 'conversation-1',
    assistant_msg_id: 'run-1',
    run_id: 'run-1',
    tool_call_id: null,
    source_tool_name: 'execute_in_skill',
    path: 'report.md',
    display_name: 'report.md',
    mime_type: 'text/markdown',
    extension: 'md',
    artifact_kind: 'markdown',
    size_bytes: 10,
    sha256: 'a'.repeat(64),
    status: 'ready',
    is_favorite: false,
    last_opened_at: null,
    preview_count: 0,
    download_count: 0,
    version_id: 'version-1',
    version_number: 1,
    created_at: '2026-06-05T00:00:00',
    updated_at: '2026-06-05T00:00:00',
    agent_name: null,
    conversation_title: null,
    url: '/api/conversations/conversation-1/artifacts/artifact-1',
    preview_url: '/api/conversations/conversation-1/artifacts/artifact-1/content',
    download_url: '/api/conversations/conversation-1/artifacts/artifact-1/download',
    ...overrides,
  }
}

function fileItem(overrides: Partial<FileItem> = {}): FileItem {
  return {
    source: 'attached',
    id: 'attach-1',
    name: 'photo.png',
    mime_type: 'image/png',
    extension: 'png',
    kind: 'image',
    size_bytes: 2048,
    preview_url: '/api/uploads/attach-1',
    download_url: '/api/uploads/attach-1',
    message_id: 'user-msg-1',
    created_at: '2026-06-05T00:00:00',
    editable: false,
    ...overrides,
  }
}

function renderPanel(view: 'list' | 'preview', selectedArtifactId = 'report') {
  const store = createStore()
  const report = artifact({ id: 'report', display_name: 'report.md', path: 'report.md' })
  const code = artifact({
    id: 'code',
    display_name: 'example.py',
    path: 'code/example.py',
    artifact_kind: 'code',
    extension: 'py',
    mime_type: 'text/x-python',
  })
  store.set(chatArtifactsAtom, {
    'conversation-1': {
      items: [report, code],
      selectedArtifactId,
    },
  })

  render(
    <Provider store={store}>
      <ArtifactPanelContent
        payload={{ conversationId: 'conversation-1', selectedArtifactId, view }}
      />
    </Provider>,
  )

  return store
}

function renderPanelWithStalePayload() {
  const store = createStore()
  const report = artifact({ id: 'report', display_name: 'report.md', path: 'report.md' })
  const code = artifact({
    id: 'code',
    display_name: 'example.py',
    path: 'code/example.py',
    artifact_kind: 'code',
    extension: 'py',
    mime_type: 'text/x-python',
  })
  store.set(chatArtifactsAtom, {
    'conversation-1': {
      items: [report, code],
      selectedArtifactId: 'code',
    },
  })

  render(
    <Provider store={store}>
      <ArtifactPanelContent
        payload={{
          conversationId: 'conversation-1',
          selectedArtifactId: 'deleted-artifact',
          view: 'preview',
        }}
      />
    </Provider>,
  )
}

describe('ArtifactPanelContent', () => {
  afterEach(() => {
    useConversationFilesMock.mockReturnValue({ data: [] })
  })

  it('shows only the session file list in list mode', () => {
    renderPanel('list')

    expect(screen.getByText('이 대화의 파일 2개')).toBeInTheDocument()
    expect(screen.queryByText(/^실행 run-/)).toBeNull()
    expect(screen.getByRole('button', { name: /report\.md/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /example\.py/ })).toBeInTheDocument()
    expect(screen.queryByTestId('artifact-preview')).not.toBeInTheDocument()
  })

  it('returns keyboard focus to the file just viewed', () => {
    renderPanel('list', 'code')
    expect(screen.getByRole('button', { name: /example\.py/ })).toHaveFocus()
  })

  it('shows only the selected preview in preview mode', () => {
    renderPanel('preview', 'code')

    expect(screen.queryByText('파일')).not.toBeInTheDocument()
    expect(screen.queryByText('파일 목록')).not.toBeInTheDocument()
    expect(screen.getByTestId('artifact-preview')).toHaveTextContent('preview:example.py')
    expect(screen.queryByRole('button', { name: /report\.md/ })).not.toBeInTheDocument()
  })

  it('does not open a different file while checking a saved version', async () => {
    const store = createStore()
    const other = artifact({ id: 'other', display_name: 'unrelated.pdf' })
    const saved = artifact({ id: 'report', version_number: 2, version_id: 'v2' })
    const conversationId = saved.conversation_id
    store.set(chatArtifactsAtom, {
      [conversationId]: { items: [other], selectedArtifactId: other.id },
    })
    const client = createTestQueryClient()
    let resolve!: (rows: ArtifactSummary[]) => void
    const pending = client.fetchQuery({
      queryKey: artifactKeys.conversation(conversationId),
      queryFn: () =>
        new Promise<ArtifactSummary[]>((done) => {
          resolve = done
        }),
    })
    render(
      <QueryClientProvider client={client}>
        <Provider store={store}>
          <ArtifactPanelContent
            payload={{ conversationId, selectedArtifactId: saved.id, view: 'preview' }}
          />
        </Provider>
      </QueryClientProvider>,
    )
    expect(screen.queryByTestId('artifact-preview')).toBeNull()
    await act(async () => {
      resolve([saved, other])
      await pending
    })
    expect(screen.queryByText(/unrelated.pdf/)).toBeNull()
    act(() => {
      store.set(chatArtifactsAtom, {
        [conversationId]: { items: [saved, other], selectedArtifactId: other.id },
      })
    })
    await waitFor(() =>
      expect(screen.getByTestId('artifact-preview')).toHaveTextContent('report.md'),
    )
  })

  it('falls back to the current store selection when payload points to a deleted artifact', () => {
    renderPanelWithStalePayload()

    expect(screen.getByTestId('artifact-preview')).toHaveTextContent('preview:example.py')
    expect(screen.queryByRole('button', { name: /report\.md/ })).not.toBeInTheDocument()
  })

  it('moves from list mode to preview mode when a file is selected', async () => {
    const store = renderPanel('list')

    await userEvent.click(screen.getByRole('button', { name: /example\.py/ }))

    expect(store.get(chatRightRailAtom)).toEqual({
      mode: 'artifacts',
      artifacts: {
        conversationId: 'conversation-1',
        selectedArtifactId: 'code',
        view: 'preview',
      },
    })
  })

  it('distinguishes repeated PDF exports without changing their filenames or versions', async () => {
    const store = createStore()
    const first = artifact({
      id: 'first',
      version_id: 'first-version',
      display_name: '시범운행 계획.pdf',
      extension: 'pdf',
      artifact_kind: 'pdf',
      created_at: '2026-12-15T10:30:00Z',
    })
    const second = {
      ...first,
      id: 'second',
      version_id: 'second-version',
      created_at: '2026-12-15T11:07:03Z',
    }
    const third = { ...second, id: 'third', version_id: 'third-version' }
    store.set(chatArtifactsAtom, {
      'conversation-1': { items: [third, first, second], selectedArtifactId: first.id },
    })
    render(
      <Provider store={store}>
        <ArtifactPanelContent payload={{ conversationId: 'conversation-1', view: 'list' }} />
      </Provider>,
    )

    expect(screen.getAllByText('시범운행 계획.pdf')).toHaveLength(3)
    expect(screen.getAllByText('PDF · v1')).toHaveLength(3)
    expect(screen.getByRole('button', { name: /같은 이름 1\/3.*19:30/ })).toBeInTheDocument()
    const target = screen.getByRole('button', { name: /같은 이름 2\/3.*20:07/ })
    expect(screen.getByRole('button', { name: /같은 이름 3\/3.*20:07/ })).toBeInTheDocument()
    target.focus()
    await userEvent.keyboard('{Enter}')
    expect(store.get(chatRightRailAtom)).toMatchObject({
      mode: 'artifacts',
      artifacts: { selectedArtifactId: second.id, view: 'preview' },
    })
  })

  it('identifies generated revisions without repeating the PDF format', () => {
    const store = createStore()
    const report = artifact({
      id: 'pdf',
      display_name: 'final.pdf',
      extension: 'pdf',
      artifact_kind: 'pdf',
      version_number: 3,
    })
    store.set(chatArtifactsAtom, {
      'conversation-1': { items: [report], selectedArtifactId: report.id },
    })
    render(
      <Provider store={store}>
        <ArtifactPanelContent payload={{ conversationId: 'conversation-1', view: 'list' }} />
      </Provider>,
    )
    expect(screen.getByText('PDF · v3')).toBeInTheDocument()
    expect(screen.queryByText(/같은 이름/)).not.toBeInTheDocument()
    expect(screen.queryByText(/PDF · PDF/)).toBeNull()
  })

  it('renders generated items with the 생성 badge', () => {
    renderPanel('list')

    expect(screen.getByText('생성된 파일')).toBeInTheDocument()
    expect(screen.getAllByText('생성').length).toBeGreaterThanOrEqual(2)
  })

  it('renders an attached file with the 첨부 badge as a read-only card', () => {
    useConversationFilesMock.mockReturnValue({ data: [fileItem({ name: 'sent.png' })] })

    renderPanel('list')

    expect(screen.getByText('내가 보낸 파일')).toBeInTheDocument()
    expect(screen.getByText('첨부')).toBeInTheDocument()
    expect(screen.getByText('이 대화의 파일 3개')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '생성 파일 모두 받기' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /sent\.png/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /제거|삭제|편집|수정|저장/ })).toBeNull()
    const download = screen.getByRole('button', { name: '다운로드' })
    expect(download.getAttribute('href')).toContain('/api/uploads/attach-1')
    expect(screen.getByText('생성된 파일')).toBeInTheDocument()
  })

  it('renders only the attachments section when there are no generated artifacts', () => {
    useConversationFilesMock.mockReturnValue({ data: [fileItem()] })

    const store = createStore()
    store.set(chatArtifactsAtom, {
      'conversation-1': { items: [], selectedArtifactId: null },
    })
    render(
      <Provider store={store}>
        <ArtifactPanelContent payload={{ conversationId: 'conversation-1', view: 'list' }} />
      </Provider>,
    )

    expect(screen.getByText('내가 보낸 파일')).toBeInTheDocument()
    expect(screen.queryByText('생성된 파일')).not.toBeInTheDocument()
  })
})
