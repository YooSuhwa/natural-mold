import { http, HttpResponse } from 'msw'
import * as Xlsx from 'xlsx'
import { afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest'
import { server } from '../../../../tests/setup'
import { render, screen, userEvent } from '../../../../tests/test-utils'
import type { ArtifactKind, ArtifactSummary } from '@/lib/types'
import { ArtifactLibraryContent } from '../artifact-library-content'

vi.mock('@/components/chat/artifacts/providers/use-artifact-binary', () => ({
  useArtifactArrayBuffer: () => ({ data: workbook, isLoading: false }),
}))
vi.mock('@rhwp/core', () => ({
  default: async () => {},
  HwpDocument: class {
    pageCount = () => 3
    renderPageSvg = (index: number) => '<svg>' + index + '</svg>'
    setDpi() {}
    free() {}
  },
}))

const book = Xlsx.utils.book_new()
Xlsx.utils.book_append_sheet(book, Xlsx.utils.aoa_to_sheet([['봄 축제']]), '안내')
Xlsx.utils.book_append_sheet(book, Xlsx.utils.aoa_to_sheet([['108명']]), '방문')
const workbook: ArrayBuffer = Xlsx.write(book, { type: 'array', bookType: 'xlsx' })

function file(name: string, artifact_kind: ArtifactKind, version_number = 2) {
  const [id, extension] = name.split('.')
  return {
    id,
    extension,
    artifact_kind,
    version_number,
    version_id: 'v' + version_number,
    conversation_id: 'conversation-1',
    display_name: name,
    mime_type: 'application/octet-stream',
    size_bytes: 120,
    updated_at: '2026-12-24T00:00:00Z',
    preview_url: '/api/artifacts/' + id + '/content',
    download_url: '/api/artifacts/' + id + '/download',
  } as ArtifactSummary
}

const files = [
  file('guide.html', 'html'),
  file('visits.xlsx', 'data'),
  file('form.hwpx', 'document'),
]

async function openLibrary(name: string) {
  const listed = Promise.withResolvers<void>()
  server.use(
    http.get('*/api/artifacts', () =>
      HttpResponse.json({ items: files, next_cursor: null, has_more: false }),
    ),
    http.get('*/api/artifacts/recent', () => HttpResponse.json([])),
    http.get('*/api/artifacts/stats', () =>
      HttpResponse.json({
        total_count: files.length,
        total_size_bytes: 360,
        favorite_count: 0,
        by_kind: [],
        recent_count_7d: 0,
      }),
    ),
    http.post('*/api/artifacts/:id/opened', () => HttpResponse.json({})),
    http.get('*/api/artifacts/:id/content', () =>
      HttpResponse.json({ text: '<h1>봄 축제</h1>', truncated: false }),
    ),
    http.get('*/api/artifacts/:id/versions', async ({ params }) => {
      await listed.promise
      const current = files.find((item) => item.id === params.id) ?? files[0]
      const items = [current, file(current.display_name, current.artifact_kind, 1)]
      return HttpResponse.json({
        current,
        items: items.map((item) => ({ ...item, original_filename: item.display_name })),
        next_cursor: null,
        read_enabled: true,
        revisions_enabled: true,
      })
    }),
    http.get('*/api/documents/capabilities', () =>
      HttpResponse.json({
        formats: {},
        revisions: true,
        editor_protocol: 1,
        editors: { html: { edit: true, operations: ['direct_edit'], max_bytes: 500 } },
      }),
    ),
  )
  const user = userEvent.setup()
  render(<ArtifactLibraryContent />)
  const open = async (label: string) =>
    user.click(await screen.findByRole('button', { name: new RegExp('^' + label) }))
  await open(name)
  return { user, open, showVersions: listed.resolve }
}

beforeAll(() =>
  Promise.all([
    import('@/components/chat/artifacts/providers/hwp-preview'),
    import('@/components/chat/artifacts/providers/xlsx-preview'),
  ]),
)
beforeEach(() => {
  vi.stubGlobal('measureTextWidth', () => 1)
  vi.stubGlobal(
    'URL',
    class extends URL {
      static createObjectURL = () => 'blob:page'
      static revokeObjectURL = () => {}
    },
  )
})
afterEach(() => {
  vi.unstubAllGlobals()
})

it.each([
  { name: 'visits.xlsx', move: '방문', place: '108명' },
  { name: 'form.hwpx', move: '다음 페이지', place: '2 / 3' },
])(
  'keeps the zoom and the place in $name when its versions arrive or are compared',
  async (sample) => {
    const { user, showVersions } = await openLibrary(sample.name)
    await user.click(await screen.findByRole('button', { name: sample.move }))
    await user.click(screen.getByRole('button', { name: '확대' }))
    const place = screen.getByText(sample.place)

    showVersions()
    const comparison = await screen.findByLabelText('비교할 버전')
    expect(screen.getByText('125%')).toBeVisible()
    expect(screen.getByText(sample.place)).toBe(place)

    await user.selectOptions(comparison, 'v1')
    expect(screen.getByText('125%')).toBeVisible()
    expect(screen.getByText(sample.place)).toBe(place)
  },
)

it('keeps the page that is open when its versions and the edit button arrive', async () => {
  const { user, showVersions } = await openLibrary('guide.html')
  const page = await screen.findByTitle('guide.html HTML 미리보기')
  await user.click(screen.getByRole('button', { name: '확대' }))

  showVersions()
  await screen.findByRole('button', { name: '원문 편집' })

  await user.click(screen.getByRole('button', { name: '축소' }))
  expect(screen.getByText('100%')).toBeVisible()
  expect(screen.getByTitle('guide.html HTML 미리보기')).toBe(page)
})

it('starts over when another version or file is opened', async () => {
  const { user, open, showVersions } = await openLibrary('form.hwpx')
  showVersions()
  const version = await screen.findByLabelText('문서 버전')
  const turnAndZoom = async () => {
    await user.click(await screen.findByRole('button', { name: '다음 페이지' }))
    await user.click(screen.getByRole('button', { name: '확대' }))
    expect(screen.getByText('2 / 3')).toBeVisible()
    expect(screen.getByText('125%')).toBeVisible()
  }

  await turnAndZoom()
  await user.selectOptions(version, 'v1')
  expect(await screen.findByText('1 / 3')).toBeVisible()
  expect(screen.getByText('100%')).toBeVisible()

  await turnAndZoom()
  await user.selectOptions(version, 'v2')
  expect(await screen.findByText('1 / 3')).toBeVisible()
  expect(screen.getByText('100%')).toBeVisible()

  await turnAndZoom()
  await open('visits.xlsx')
  expect(await screen.findByText('봄 축제')).toBeVisible()
  expect(screen.getByText('100%')).toBeVisible()

  await open('form.hwpx')
  expect(await screen.findByText('1 / 3')).toBeVisible()
  expect(screen.getByText('100%')).toBeVisible()
})
