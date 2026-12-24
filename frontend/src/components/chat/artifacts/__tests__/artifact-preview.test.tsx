import { getArtifactArrayBuffer } from '@/lib/api/artifacts'
import { PreviewPageScope } from '@/lib/hooks/use-preview-page'
import { DocumentPreviewShell } from '../providers/document-preview-shell'
import { describe, expect, it, vi, beforeAll, beforeEach } from 'vitest'
import { render, screen, userEvent, waitFor, within } from '../../../../../tests/test-utils'
import { apiFetchBinary } from '@/lib/api/client'
import { getArtifactTextContent } from '@/lib/api/artifacts'
import type { ArtifactSummary, ArtifactTextContent } from '@/lib/types'
import { ArtifactPreview } from '../artifact-preview'

vi.mock('@/lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api/client')>()),
  apiFetchBinary: vi.fn(),
}))

const pdfEngine = vi.hoisted(() => ({
  getDocument: vi.fn(),
  destroy: vi.fn(),
  cancel: vi.fn(),
  GlobalWorkerOptions: { workerSrc: '' },
}))

vi.mock('pdfjs-dist', () => ({
  ...pdfEngine,
  version: '6.2.108',
  TextLayer: class {
    render = vi.fn()
    cancel = pdfEngine.cancel
  },
}))

vi.mock('@rhwp/core', () => ({
  default: vi.fn(),
  HwpDocument: class {
    setDpi = vi.fn()
    free = vi.fn()
    pageCount = () => 3
    renderPageSvg = (index: number) => '<svg>' + index + '</svg>'
  },
}))

vi.mock('@/lib/api/artifacts', () => ({
  getArtifactArrayBuffer: vi.fn(async () => new ArrayBuffer(8)),
  artifactKeys: {
    binary: (id: string, version: string) => ['binary', id, version],
    content: (artifactId: string | null | undefined, versionId: string | null | undefined) =>
      ['artifacts', 'content', artifactId ?? 'none', versionId ?? 'none'] as const,
  },
  getArtifactTextContent: vi.fn(),
}))

const mockedGetArtifactTextContent = vi.mocked(getArtifactTextContent)

function artifact(overrides: Partial<ArtifactSummary>): ArtifactSummary {
  return {
    id: 'artifact-1',
    agent_id: 'agent-1',
    conversation_id: 'conversation-1',
    assistant_msg_id: 'run-1',
    run_id: 'run-1',
    tool_call_id: null,
    source_tool_name: 'execute_in_skill',
    path: 'data.csv',
    display_name: 'data.csv',
    mime_type: 'text/csv',
    extension: 'csv',
    artifact_kind: 'data',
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

function content(text: string): ArtifactTextContent {
  return {
    text,
    truncated: false,
    mime_type: 'text/plain',
    size_bytes: text.length,
  }
}

beforeAll(
  () =>
    Promise.all([
      import('@/components/chat/markdown-code-highlighter'),
      import('../providers/markdown-preview'),
    ]),
  30_000,
)

describe('ArtifactPreview data viewers', () => {
  it('keeps the page visible but prevents selecting stale text while the version changes', () => {
    const preview = (refreshing: boolean) => (
      <DocumentPreviewShell title="계획서" refreshing={refreshing}>
        기존 본문
      </DocumentPreviewShell>
    )
    const view = render(preview(true))
    const body = screen.getByText('기존 본문')
    expect(body).toHaveAttribute('inert')
    expect(body).toBeVisible()
    view.rerender(preview(false))
    expect(screen.getByText('기존 본문')).toBe(body)
    expect(body).not.toHaveAttribute('inert')
  })
  beforeEach(() => {
    pdfEngine.getDocument.mockReset()
    pdfEngine.destroy.mockClear()
    pdfEngine.cancel.mockClear()
    mockedGetArtifactTextContent.mockReset()
    vi.mocked(apiFetchBinary).mockReset()
  })

  it('repaints an open Hangul page on the same surface and drops it on read failure', async () => {
    const user = userEvent.setup()
    const file = artifact({
      extension: 'hwpx',
      mime_type: 'application/x-hwpx',
      display_name: '문서.hwpx',
      artifact_kind: 'document',
    })
    const view = (version_id: string) => (
      <PreviewPageScope documentKey="same">
        <ArtifactPreview
          artifact={{
            ...file,
            version_id,
            preview_url: file.preview_url + '?version_id=' + version_id,
          }}
        />
      </PreviewPageScope>
    )
    const url = vi.fn(() => 'blob:page')
    vi.stubGlobal('measureTextWidth', vi.fn())
    vi.stubGlobal(
      'URL',
      class extends URL {
        static createObjectURL = url
        static revokeObjectURL = vi.fn()
      },
    )
    try {
      const { rerender } = render(view('v1'))
      await user.click(await screen.findByRole('button', { name: '다음 페이지' }))
      expect(getArtifactArrayBuffer).toHaveBeenCalledWith(
        expect.stringContaining(file.preview_url + '?version_id=v1&cv=2&render_hwpx=true'),
        undefined,
      )
      await screen.findByText('2 / 3')
      const page = screen.getByRole('img', { name: '문서.hwpx' })
      url.mockClear()
      rerender(view('v2'))
      await waitFor(() => expect(url).toHaveBeenCalled())
      expect(getArtifactArrayBuffer).toHaveBeenCalledWith(
        expect.stringContaining(file.preview_url + '?version_id=v2&cv=2&render_hwpx=true'),
        undefined,
      )
      expect(screen.getByRole('img', { name: '문서.hwpx' })).toBe(page)
      expect(screen.getByText('2 / 3')).toBeVisible()
      vi.mocked(getArtifactArrayBuffer).mockRejectedValueOnce(new Error('denied'))
      rerender(view('v3'))
      await screen.findByRole('alert')
      expect(page).not.toBeInTheDocument()
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it.each([{ id: 'second' }, { version_id: 'version-2' }])(
    'starts Hangul previews on the first page after changing %o',
    async (change) => {
      const user = userEvent.setup()
      const file = artifact({
        extension: 'hwpx',
        mime_type: 'application/x-hwpx',
        display_name: '문서.hwpx',
        artifact_kind: 'document',
      })
      vi.stubGlobal('measureTextWidth', vi.fn())
      vi.stubGlobal(
        'URL',
        class extends URL {
          static createObjectURL = vi.fn(() => 'blob:test')
          static revokeObjectURL = vi.fn()
        },
      )
      try {
        const { rerender, unmount } = render(<ArtifactPreview artifact={file} />)
        await screen.findByRole('img', { name: file.display_name })
        const next = () => screen.getByRole('button', { name: '다음 페이지' })
        const previous = () => screen.getByRole('button', { name: '이전 페이지' })
        await user.click(next())
        await waitFor(() => expect(previous()).toBeEnabled())
        rerender(<ArtifactPreview artifact={{ ...file, ...change, display_name: '다음.hwpx' }} />)
        await screen.findByRole('img', { name: '다음.hwpx' })
        await waitFor(() => expect(previous()).toBeDisabled())
        expect(next()).toBeEnabled()
        unmount()
      } finally {
        vi.unstubAllGlobals()
      }
    },
  )

  it('renders csv content as a table preview', async () => {
    mockedGetArtifactTextContent.mockResolvedValue(content('name,score\nAda,10\nLinus,8'))

    render(<ArtifactPreview artifact={artifact({ extension: 'csv', mime_type: 'text/csv' })} />)

    const table = await screen.findByRole('table')
    expect(within(table).getByRole('columnheader', { name: 'name' })).toBeInTheDocument()
    expect(within(table).getByRole('columnheader', { name: 'score' })).toBeInTheDocument()
    expect(within(table).getByText('Ada')).toBeInTheDocument()
    expect(within(table).getByText('Linus')).toBeInTheDocument()
  })

  it('renders json content as a structured tree preview', async () => {
    mockedGetArtifactTextContent.mockResolvedValue(
      content('{"project":{"name":"Moldy"},"items":[1,true]}'),
    )

    render(
      <ArtifactPreview
        artifact={artifact({
          artifact_kind: 'code',
          extension: 'json',
          mime_type: 'application/json',
        })}
      />,
    )

    await waitFor(() => expect(screen.getByText('project')).toBeInTheDocument())
    expect(screen.getByText('name')).toBeInTheDocument()
    expect(screen.getByText('"Moldy"')).toBeInTheDocument()
    expect(screen.getByText('items')).toBeInTheDocument()
  })

  it('renders yaml and toml content as structured tree previews', async () => {
    mockedGetArtifactTextContent.mockResolvedValueOnce(content('project:\n  name: Moldy\ncount: 2'))
    const { unmount } = render(
      <ArtifactPreview
        artifact={artifact({
          artifact_kind: 'code',
          extension: 'yaml',
          mime_type: 'application/yaml',
        })}
      />,
    )

    await waitFor(() => expect(screen.getByText('project')).toBeInTheDocument())
    expect(screen.getByText('"Moldy"')).toBeInTheDocument()
    expect(screen.getByText('count')).toBeInTheDocument()
    unmount()

    mockedGetArtifactTextContent.mockResolvedValueOnce(
      content('[project]\nname = "Moldy"\ncount = 2'),
    )
    render(
      <ArtifactPreview
        artifact={artifact({
          artifact_kind: 'code',
          extension: 'toml',
          mime_type: 'application/toml',
        })}
      />,
    )

    await waitFor(() => expect(screen.getByText('project')).toBeInTheDocument())
    expect(screen.getByText('"Moldy"')).toBeInTheDocument()
    expect(screen.getByText('count')).toBeInTheDocument()
  })

  it('renders raw text in code preview mode', async () => {
    mockedGetArtifactTextContent.mockResolvedValue(content('const answer = 42'))

    render(
      <ArtifactPreview
        artifact={artifact({
          artifact_kind: 'code',
          extension: 'ts',
          mime_type: 'text/typescript',
        })}
        previewMode="code"
      />,
    )

    await waitFor(() => expect(screen.getByText('const answer = 42')).toBeInTheDocument())
  })

  const pdf = artifact({
    artifact_kind: 'pdf',
    extension: 'pdf',
    mime_type: 'application/pdf',
    preview_url: '/api/artifacts/artifact-1/content?version_id=version-1',
  })

  it.each(['denied', 'wrong type', 'missing header'])(
    'keeps %s responses out of the PDF renderer',
    async (reason) => {
      const api = vi.mocked(apiFetchBinary)
      if (reason === 'denied') api.mockRejectedValueOnce(new Error('rhwp internal'))
      else
        api.mockResolvedValueOnce(
          new Blob([reason === 'wrong type' ? '%PDF-1.7' : 'rhwp internal'], {
            type: reason === 'wrong type' ? 'text/html' : 'application/pdf',
          }),
        )
      const { container } = render(<ArtifactPreview artifact={pdf} />)
      await screen.findByRole('alert')
      expect(screen.queryByText(/rhwp/i)).not.toBeInTheDocument()
      expect(container.querySelector('iframe')).toBeNull()
      expect(screen.queryByTestId('pdf-page')).toBeNull()
      expect(pdfEngine.getDocument).not.toHaveBeenCalled()
    },
  )

  it('keeps the current PDF page when reopening the same document in a wider panel', async () => {
    vi.mocked(apiFetchBinary).mockResolvedValue(new Blob(['%PDF-1.7'], { type: 'application/pdf' }))
    const page = {
      getViewport: () => ({ width: 320, height: 240, userUnit: 1 }),
      render: () => ({ promise: Promise.resolve(), cancel: vi.fn() }),
      streamTextContent: vi.fn(),
      cleanup: vi.fn(),
    }
    const getPage = vi.fn(async () => page)
    pdfEngine.getDocument.mockReturnValue({
      promise: Promise.resolve({ numPages: 2, getPage }),
      destroy: pdfEngine.destroy,
    })
    const view = (key: string) => (
      <PreviewPageScope documentKey="one">
        <ArtifactPreview key={key} artifact={pdf} />
      </PreviewPageScope>
    )
    const { rerender } = render(view('narrow'))
    await userEvent.click(await screen.findByRole('button', { name: '다음 페이지' }))
    await screen.findByText('2 / 2')
    rerender(view('wide'))
    await waitFor(() => expect(pdfEngine.getDocument).toHaveBeenCalledTimes(2))
    await screen.findByTestId('pdf-page')
    expect(screen.getByText('2 / 2')).toBeVisible()
    expect(getPage).toHaveBeenLastCalledWith(2)
  })

  it('checks the versioned PDF before opening it and releases it on close', async () => {
    vi.mocked(apiFetchBinary).mockResolvedValue(new Blob(['%PDF-1.7'], { type: 'application/pdf' }))
    const page = {
      getViewport: () => ({ width: 320, height: 240, userUnit: 1 }),
      render: () => ({ promise: Promise.resolve(), cancel: vi.fn() }),
      streamTextContent: vi.fn(),
      cleanup: vi.fn(),
    }
    const getPage = vi.fn(async () => page)
    pdfEngine.getDocument.mockReturnValue({
      promise: Promise.resolve({ numPages: 2, getPage }),
      destroy: pdfEngine.destroy,
    })
    const { container, rerender, unmount } = render(<ArtifactPreview artifact={pdf} />)
    await screen.findByTestId('pdf-page')
    expect(container.querySelector('iframe')).toBeNull()
    expect(apiFetchBinary).toHaveBeenCalledWith(
      'http://localhost:8001' + pdf.preview_url + '&cv=2',
      expect.any(AbortSignal),
    )
    expect(new TextDecoder().decode(pdfEngine.getDocument.mock.calls[0][0].data)).toEqual(
      '%PDF-1.7',
    )
    expect(pdfEngine.GlobalWorkerOptions.workerSrc).toEqual(
      new URL('/vendor/pdfjs/6.2.108/pdf.worker.min.mjs', window.location.href).href,
    )
    await userEvent.click(screen.getByRole('button', { name: '다음 페이지' }))
    await waitFor(() => expect(getPage).toHaveBeenLastCalledWith(2))
    rerender(
      <ArtifactPreview
        artifact={{
          ...pdf,
          version_id: 'v2',
          preview_url: '/api/artifacts/artifact-1/content?version_id=v2',
        }}
      />,
    )
    await waitFor(() => expect(getPage).toHaveBeenLastCalledWith(1))
    expect(pdfEngine.destroy).toHaveBeenCalledTimes(1)
    expect(apiFetchBinary).toHaveBeenLastCalledWith(
      'http://localhost:8001/api/artifacts/artifact-1/content?version_id=v2&cv=2',
      expect.any(AbortSignal),
    )
    unmount()
    expect(pdfEngine.destroy).toHaveBeenCalledTimes(2)
    expect(pdfEngine.cancel).toHaveBeenCalled()
    expect(page.cleanup).toHaveBeenCalled()
  })

  it('shows a safe error when the PDF worker rejects the checked bytes', async () => {
    vi.mocked(apiFetchBinary).mockResolvedValueOnce(
      new Blob(['%PDF-1.7'], { type: 'application/pdf' }),
    )
    pdfEngine.getDocument.mockImplementationOnce(() => ({
      promise: Promise.reject(new Error('worker-internal')),
      destroy: vi.fn(),
    }))
    render(<ArtifactPreview artifact={pdf} />)
    expect(await screen.findByRole('alert')).toBeVisible()
    expect(screen.queryByText(/worker-internal/)).toBeNull()
    expect(screen.queryByTestId('pdf-page')).toBeNull()
  })

  it('uses preview urls for embeddable media artifacts', () => {
    const { container, rerender } = render(
      <ArtifactPreview
        artifact={artifact({
          artifact_kind: 'video',
          extension: 'mp4',
          mime_type: 'video/mp4',
          preview_url: '/api/artifacts/artifact-1/content',
          download_url: '/api/artifacts/artifact-1/download',
        })}
      />,
    )
    expect(container.querySelector('video')?.getAttribute('src')).toBe(
      'http://localhost:8001/api/artifacts/artifact-1/content?cv=2',
    )

    rerender(
      <ArtifactPreview
        artifact={artifact({
          artifact_kind: 'audio',
          extension: 'mp3',
          mime_type: 'audio/mpeg',
          preview_url: '/api/artifacts/artifact-1/content',
          download_url: '/api/artifacts/artifact-1/download',
        })}
      />,
    )
    expect(container.querySelector('audio')?.getAttribute('src')).toBe(
      'http://localhost:8001/api/artifacts/artifact-1/content?cv=2',
    )
  })
})

describe('Large document preview', () => {
  const source = '<p>처음</p><p>끝</p>'
  const blob = new Blob([source], { type: 'text/plain' })
  const doc = artifact({
    artifact_kind: 'html',
    extension: 'html',
    mime_type: 'text/html',
    size_bytes: blob.size,
  })
  const prefix = { ...content('<p>처음</p>'), truncated: true, size_bytes: blob.size }
  beforeEach(() => {
    mockedGetArtifactTextContent.mockResolvedValue(prefix)
    vi.mocked(apiFetchBinary).mockReset().mockResolvedValue(blob)
  })

  it('requests full HTML only on demand, keeps sandbox and drops it on version change', async () => {
    const { container, rerender } = render(<ArtifactPreview artifact={doc} />)
    const show = await screen.findByRole('button', { name: '전체 보기' })
    expect(apiFetchBinary).not.toHaveBeenCalled()
    await userEvent.click(show)
    await waitFor(() =>
      expect(container.querySelector('iframe')).toHaveAttribute(
        'srcdoc',
        expect.stringContaining(source),
      ),
    )
    expect(container.querySelector('iframe')).toHaveAttribute('sandbox', '')
    expect(apiFetchBinary).toHaveBeenCalledWith(
      '/api/artifacts/artifact-1/content?version_id=version-1&full_text=true',
      expect.any(AbortSignal),
    )
    rerender(<ArtifactPreview artifact={{ ...doc, version_id: 'v2' }} />)
    expect(await screen.findByRole('button', { name: '전체 보기' })).toBeVisible()
    expect(container.querySelector('iframe')).toHaveAttribute(
      'srcdoc',
      expect.stringContaining(prefix.text),
    )
  })

  it('keeps the partial preview on an incomplete response and retries with the upload id', async () => {
    vi.mocked(apiFetchBinary).mockResolvedValueOnce(new Blob(['short']))
    render(<ArtifactPreview artifact={doc} textLoader={async () => prefix} previewMode="code" />)
    await userEvent.click(await screen.findByRole('button', { name: '전체 보기' }))
    expect(await screen.findByRole('alert')).toBeVisible()
    const visibleSource = (text: string) =>
      screen.findByText((_, node) => node?.tagName === 'CODE' && node.textContent === text)
    expect(await visibleSource(prefix.text)).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: '다시 시도' }))
    expect(await visibleSource(source)).toBeVisible()
    expect(apiFetchBinary).toHaveBeenLastCalledWith(
      '/api/uploads/artifact-1',
      expect.any(AbortSignal),
    )
  })
  it('keeps existing untruncated Markdown in a single view', async () => {
    const markdown = '# 시작\n\n' + ('a'.repeat(21000) + '\n\n').repeat(5) + '## 마지막'
    mockedGetArtifactTextContent.mockResolvedValue(content(markdown))
    render(
      <ArtifactPreview
        artifact={artifact({
          artifact_kind: 'markdown',
          extension: 'md',
          mime_type: 'text/markdown',
        })}
      />,
    )
    expect(await screen.findByText('시작', {}, { timeout: 5000 })).toBeVisible()
    expect(screen.getByText('마지막')).toBeVisible()
    expect(screen.queryByRole('combobox', { name: '문서 구간' })).toBeNull()
    expect(apiFetchBinary).not.toHaveBeenCalled()
  })
  it('paginates full Markdown on block boundaries and shows the last section', async () => {
    const markdown =
      '# 시작\n\n' +
      ('a'.repeat(21000) + '\n\n').repeat(5) +
      '| 항목 | 값 |\n| --- | --- |\n| 합계 | 검토완료 |\n\n## 마지막'
    const raw = new Blob([markdown], { type: 'text/plain' })
    mockedGetArtifactTextContent.mockResolvedValue({
      ...prefix,
      text: '# 시작',
      size_bytes: raw.size,
    })
    vi.mocked(apiFetchBinary).mockResolvedValue(raw)
    render(
      <ArtifactPreview
        artifact={artifact({
          artifact_kind: 'markdown',
          extension: 'md',
          mime_type: 'text/markdown',
        })}
      />,
    )
    await userEvent.click(await screen.findByRole('button', { name: '전체 보기' }))
    const select = await screen.findByRole('combobox', { name: '문서 구간' })
    const options = within(select).getAllByRole('option')
    await userEvent.selectOptions(select, String(options.length - 1))
    expect(screen.getByRole('cell', { name: '검토완료' })).toBeVisible()
    expect(screen.getByText('마지막')).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: '이전' }))
    expect(screen.queryByText('마지막')).toBeNull()
  })

  it('copies the entire selected version even before expanding it', async () => {
    const user = userEvent.setup()
    render(<ArtifactPreview artifact={doc} />)
    await user.click(await screen.findByRole('button', { name: '원문 복사' }))
    await waitFor(async () => expect(await navigator.clipboard.readText()).toBe(source))
    expect(screen.getByRole('button', { name: '전체 보기' })).toBeVisible()
  })
  it('cancels a pending source copy when the selected version changes', async () => {
    const user = userEvent.setup()
    await navigator.clipboard.writeText('keep')
    let finish!: (blob: Blob) => void
    vi.mocked(apiFetchBinary).mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve
      }),
    )
    const { rerender } = render(<ArtifactPreview artifact={doc} />)
    await user.click(await screen.findByRole('button', { name: '원문 복사' }))
    const signal = vi.mocked(apiFetchBinary).mock.calls[0][1]
    rerender(<ArtifactPreview artifact={{ ...doc, version_id: 'new-version' }} />)
    finish(blob)
    await waitFor(() => expect(signal?.aborted).toBe(true))
    await waitFor(() => expect(screen.getByRole('button', { name: '원문 복사' })).toBeEnabled())
    expect(await navigator.clipboard.readText()).toBe('keep')
  })

  it('leaves the clipboard alone if permission is revoked while the prefix is visible', async () => {
    const user = userEvent.setup()
    await navigator.clipboard.writeText('keep')
    vi.mocked(apiFetchBinary).mockRejectedValueOnce(new Error('not found'))
    render(<ArtifactPreview artifact={doc} />)
    await user.click(await screen.findByRole('button', { name: '원문 복사' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '원문 복사' })).toBeEnabled())
    expect(apiFetchBinary).toHaveBeenCalledTimes(1)
    expect(await navigator.clipboard.readText()).toBe('keep')
  })
})

describe('Common Office and Hangul viewer', () => {
  it('keeps renderer errors out of the user interface', () => {
    render(
      <DocumentPreviewShell
        artifact={artifact({})}
        title="문서"
        error="rhwp: internal worker failure"
      >
        본문
      </DocumentPreviewShell>,
    )
    expect(screen.queryByText(/rhwp/)).not.toBeInTheDocument()
    expect(screen.getByText('미리보기를 열 수 없습니다')).toBeVisible()
  })
  it('zooms the body only and resets on version change', async () => {
    const user = userEvent.setup()
    const preview = (version: string) => (
      <DocumentPreviewShell artifact={artifact({ version_id: version })} title="문서">
        본문
      </DocumentPreviewShell>
    )
    const view = render(preview('v1'))
    await user.click(screen.getByRole('button', { name: '확대' }))
    expect(screen.getByText('125%')).toBeVisible()
    expect(screen.getByText('본문')).toHaveClass('[zoom:1.25]')
    view.rerender(preview('v2'))
    expect(screen.getByText('100%')).toBeVisible()
  })
})
