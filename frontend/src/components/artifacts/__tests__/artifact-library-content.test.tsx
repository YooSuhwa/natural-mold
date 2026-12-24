import { http, HttpResponse } from 'msw'
import { server } from '../../../../tests/setup'
import { ConvertDocument } from '../convert-document'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, userEvent } from '../../../../tests/test-utils'
import type { ArtifactSummary } from '@/lib/types'
import { ArtifactLibraryContent } from '../artifact-library-content'
import { DocumentRevisions } from '../document-revisions'
import { DocumentEditor } from '@/components/chat/context/document-editor'
import { finishRevision, requestRevision, listArtifactVersions } from '@/lib/api/artifacts'
vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }))

vi.mock('@/lib/api/artifacts', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api/artifacts')>()),
  finishRevision: vi.fn(),
  requestRevision: vi.fn(),
  listArtifactVersions: vi.fn(async () => ({ items: [], next_cursor: null })),
}))

const mocks = vi.hoisted(() => ({
  fetchNextPage: vi.fn(),
  mutate: vi.fn(),
  useArtifactLibrary: vi.fn(),
  useRecentArtifacts: vi.fn(),
}))

vi.mock('@/lib/hooks/use-agents', () => ({
  useAgentSummaries: () => ({ data: [] }),
}))

vi.mock('@/lib/hooks/use-artifact-library', () => ({
  useArtifactLibrary: mocks.useArtifactLibrary,
  useArtifactLibraryStats: () => ({ data: undefined }),
  useRecentArtifacts: mocks.useRecentArtifacts,
  useRecordArtifactOpened: () => ({ mutate: mocks.mutate }),
  useSetArtifactFavorite: () => ({ mutate: mocks.mutate }),
}))

vi.mock('@/components/chat/artifacts/artifact-preview', () => ({
  ArtifactPreview: ({ artifact }: { artifact: ArtifactSummary | null }) => (
    <div data-testid="artifact-preview" data-src={artifact?.preview_url}>
      {artifact?.display_name ?? 'empty'}
    </div>
  ),
}))

function artifact(overrides: Partial<ArtifactSummary> = {}): ArtifactSummary {
  return {
    id: 'artifact-1',
    agent_id: 'agent-1',
    conversation_id: 'conversation-1',
    assistant_msg_id: 'message-1',
    run_id: 'run-1',
    tool_call_id: null,
    source_tool_name: 'execute_in_skill',
    path: 'report.md',
    display_name: 'report.md',
    mime_type: 'text/markdown',
    extension: 'md',
    artifact_kind: 'markdown',
    size_bytes: 120,
    sha256: 'a'.repeat(64),
    status: 'ready',
    is_favorite: false,
    last_opened_at: null,
    preview_count: 0,
    download_count: 0,
    version_id: 'version-1',
    version_number: 1,
    created_at: '2026-06-05T00:00:00Z',
    updated_at: '2026-06-05T00:00:00Z',
    agent_name: null,
    conversation_title: null,
    url: '/api/conversations/conversation-1/artifacts/artifact-1',
    preview_url: '/api/conversations/conversation-1/artifacts/artifact-1/content',
    download_url: '/api/conversations/conversation-1/artifacts/artifact-1/download',
    ...overrides,
  }
}

describe('ArtifactLibraryContent', () => {
  beforeEach(() => {
    mocks.fetchNextPage.mockReset()
    mocks.mutate.mockReset()
    mocks.useArtifactLibrary.mockReset()
    mocks.useRecentArtifacts.mockReset()
    mocks.useRecentArtifacts.mockReturnValue({ data: [] })
  })

  it('requests the next page when more library artifacts are available', async () => {
    mocks.useArtifactLibrary.mockReturnValue({
      data: {
        pages: [
          {
            items: [artifact()],
            next_cursor: 'cursor-2',
            has_more: true,
          },
        ],
      },
      isLoading: false,
      hasNextPage: true,
      isFetchingNextPage: false,
      fetchNextPage: mocks.fetchNextPage,
    })

    render(<ArtifactLibraryContent />)

    await userEvent.click(screen.getByRole('button', { name: '더 보기' }))

    expect(mocks.fetchNextPage).toHaveBeenCalledTimes(1)
  })

  it('keeps the preview empty when the active filters have no matching artifacts', () => {
    mocks.useArtifactLibrary.mockReturnValue({
      data: {
        pages: [
          {
            items: [],
            next_cursor: null,
            has_more: false,
          },
        ],
      },
      isLoading: false,
      hasNextPage: false,
      isFetchingNextPage: false,
      fetchNextPage: mocks.fetchNextPage,
    })
    mocks.useRecentArtifacts.mockReturnValue({
      data: [artifact({ id: 'recent-artifact', display_name: 'recent.md' })],
    })

    render(<ArtifactLibraryContent />)

    expect(screen.getByText('조건에 맞는 파일이 없습니다.')).toBeInTheDocument()
    expect(screen.getByTestId('artifact-preview')).toHaveTextContent('empty')
  })

  it('clears a recent selection when the active filters exclude it', async () => {
    const recentArtifact = artifact({ id: 'recent-artifact', display_name: 'recent.md' })
    const libraryArtifact = artifact({ id: 'library-artifact', display_name: 'library.md' })
    mocks.useArtifactLibrary.mockImplementation((params: { q?: string | null }) => ({
      data: {
        pages: [
          {
            items: params.q ? [] : [libraryArtifact],
            next_cursor: null,
            has_more: false,
          },
        ],
      },
      isLoading: false,
      hasNextPage: false,
      isFetchingNextPage: false,
      fetchNextPage: mocks.fetchNextPage,
    }))
    mocks.useRecentArtifacts.mockReturnValue({
      data: [recentArtifact],
    })

    render(<ArtifactLibraryContent />)

    await userEvent.click(screen.getByRole('button', { name: /recent\.md/ }))
    expect(screen.getByTestId('artifact-preview')).toHaveTextContent('recent.md')

    await userEvent.type(screen.getByLabelText('파일 검색'), 'missing')

    expect(screen.getByText('조건에 맞는 파일이 없습니다.')).toBeInTheDocument()
    const shown = screen
      .getAllByTestId('artifact-preview')
      .filter((preview) => !preview.closest('[hidden]'))
    expect(shown.map((preview) => preview.textContent)).toEqual(['empty'])
  })
})

it('compares a pinned version and keeps editing disabled during rollback', async () => {
  const current = artifact({ version_number: 2, version_id: 'version-2' })
  const old = { ...artifact(), original_filename: 'before.md', is_current: false }
  vi.mocked(listArtifactVersions).mockResolvedValueOnce({
    current,
    items: [{ ...current, original_filename: 'report.md', is_current: true }, old],
    next_cursor: null,
    read_enabled: true,
    revisions_enabled: false,
  })
  render(<DocumentRevisions current={current} pin="" setPin={vi.fn()} onSaved={vi.fn()} />)
  const [version, comparison] = await screen.findAllByRole('combobox')
  expect(version).toHaveValue(current.version_id)
  await userEvent.setup().selectOptions(comparison, old.version_id)
  expect(screen.getAllByTestId('artifact-preview').map((n) => n.textContent)).toEqual([
    'report.md',
    'before.md',
  ])
  expect(screen.getAllByRole('button')).toHaveLength(1)
})

describe('chat document references', () => {
  const ref = {
    kind: 'artifact',
    id: 'artifact-1',
    version_id: 'version-2',
    label: 'report.md v2',
  } as const
  async function openEditor() {
    const current = artifact({ version_number: 2, version_id: ref.version_id })
    vi.mocked(listArtifactVersions).mockResolvedValue({
      items: [current, artifact()].map((item) => ({
        ...item,
        original_filename: item.display_name,
        is_current: item.version_number === 2,
      })),
      current,
      read_enabled: true,
      revisions_enabled: true,
      next_cursor: null,
    })
    const update = vi.fn()
    render(
      <DocumentEditor
        conversationId="conversation-1"
        selected={[ref]}
        add={vi.fn()}
        update={update}
      />,
    )
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: /문서 열기/ }))
    await screen.findByLabelText('문서 버전')
    return { update, user }
  }
  it('pins the chosen version when the editor closes', async () => {
    const { update, user } = await openEditor()
    await user.selectOptions(screen.getByLabelText('문서 버전'), 'version-1')
    await user.keyboard('{Escape}')
    expect(update).toHaveBeenCalledWith(ref, {
      ...ref,
      version_id: 'version-1',
      label: 'report.md v1',
    })
  })
  it('shows the saved number in the next message', async () => {
    vi.mocked(requestRevision).mockResolvedValue({
      proposal_id: 'p',
      request_id: 'r',
      base_version_id: ref.version_id,
      digest: 'd',
      mode: 'edit',
      preview_url: '/sample',
    })
    vi.mocked(finishRevision).mockResolvedValue({
      artifact_id: ref.id,
      version_id: 'version-3',
      version_number: 3,
    })
    const { update, user } = await openEditor()
    await user.click(screen.getByText('문구 수정'))
    await user.type(screen.getByPlaceholderText('기존 문구를 정확히 입력하세요'), 'old')
    await user.type(screen.getByPlaceholderText('새 문구'), 'new')
    await user.click(screen.getByText('변경 검토'))
    await user.click(await screen.findByText('저장 확정'))
    await vi.waitFor(() =>
      expect(update).toHaveBeenCalledWith(ref, {
        ...ref,
        version_id: 'version-3',
        label: 'report.md v3',
      }),
    )
  })
})

it('reopens the conversion receipt version even if the result already has a newer edit', async () => {
  server.use(
    http.get('*/api/documents/capabilities', () =>
      HttpResponse.json({ conversions: { pdf: ['md'] }, formats: {}, read_v2: false }),
    ),
    http.post('*/api/documents/convert', () =>
      HttpResponse.json({ artifact_id: 'copy', version_id: 'created' }),
    ),
  )
  const current = artifact({
    id: 'copy',
    version_id: 'edited',
    version_number: 2,
    display_name: 'report.md',
  })
  vi.mocked(listArtifactVersions).mockResolvedValueOnce({
    current,
    items: [
      { ...current, is_current: true, original_filename: 'report.md' },
      {
        ...artifact({ id: 'copy', version_id: 'created' }),
        original_filename: 'report.md',
        is_current: false,
      },
    ],
    next_cursor: null,
    read_enabled: true,
    revisions_enabled: true,
  })
  render(
    <ConvertDocument
      artifact={artifact({
        extension: 'pdf',
        artifact_kind: 'pdf',
        display_name: 'report.pdf',
        mime_type: 'application/pdf',
      })}
      target="conversation-1"
    />,
  )
  await userEvent.click(await screen.findByRole('button', { name: '변환 · MD' }))
  await userEvent.click(await screen.findByRole('button', { name: '변환본 만들기' }))
  expect(await screen.findByTestId('artifact-preview')).toHaveAttribute(
    'data-src',
    '/api/artifacts/copy/content?version_id=created',
  )
})

it('connects the displayed version only on request and shows which version chat follows', async () => {
  const current = artifact({
    display_name: '현황.xlsx',
    extension: 'xlsx',
    version_id: 'rev3',
    version_number: 3,
  })
  const linked = {
    generation: 5,
    document: {
      id: current.id,
      name: current.display_name,
      version_id: current.version_id,
      version_number: 3,
      policy: 'follow',
      current: true,
      edit_target_id: null,
      proposal: null,
    },
  }
  let requested: unknown
  const url = '*/api/conversations/conversation-1/working-document'
  server.use(
    http.get('*/api/documents/capabilities', () =>
      HttpResponse.json({
        conversions: { xlsx: ['pdf'] },
        formats: { xlsx: 'application/xlsx' },
        read_v2: true,
        editor_protocol: 1,
        revisions: true,
      }),
    ),
    http.get(url, () => HttpResponse.json(requested ? linked : { generation: 4, document: null })),
    http.put(url, async ({ request }) => {
      requested = await request.json()
      return HttpResponse.json(linked)
    }),
  )
  render(<ConvertDocument artifact={current} target={current.conversation_id} />)
  const connect = await screen.findByRole('button', { name: '이 문서로 대화' })
  expect(requested).toBeUndefined()
  await userEvent.click(connect)
  expect(await screen.findByRole('button', { name: '대화에 연결됨 · v3' })).toBeDisabled()
  expect(requested).toEqual({
    artifact_id: current.id,
    pinned_version_id: 'rev3',
    policy: 'follow',
    expected_generation: 4,
  })
})

it('offers a retry when conversion is interrupted without blaming the file', async () => {
  server.use(
    http.get('*/api/documents/capabilities', () =>
      HttpResponse.json({ conversions: { pptx: ['pdf'] }, formats: {}, read_v2: false }),
    ),
    http.post('*/api/documents/convert', () =>
      HttpResponse.json(
        { error: { code: 'HTTP_503', message: 'DOCUMENT_ENGINE_INTERRUPTED' } },
        { status: 503 },
      ),
    ),
  )
  const source = artifact({ display_name: 'proposal.pptx', extension: 'pptx' })
  render(<ConvertDocument artifact={source} target={source.conversation_id} />)
  await userEvent.click(await screen.findByRole('button', { name: '변환 · PDF' }))
  await userEvent.click(await screen.findByRole('button', { name: '변환본 만들기' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(
    '변환 서비스에 연결하지 못했어요. 잠시 후 다시 시도해 주세요.',
  )
  expect(screen.getByRole('button', { name: '변환본 만들기' })).toBeEnabled()
})
