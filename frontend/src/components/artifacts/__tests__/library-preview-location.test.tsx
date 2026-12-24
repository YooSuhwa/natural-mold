import { delay, http, HttpResponse } from 'msw'
import { useState } from 'react'
import * as Xlsx from 'xlsx'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { server } from '../../../../tests/setup'
import { fireEvent } from '@testing-library/react'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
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

function Visits() {
  const [here, setHere] = useState(true)
  return (
    <>
      <button onClick={() => setHere(!here)}>다른 화면</button>
      {here && <ArtifactLibraryContent />}
    </>
  )
}

function renderLibrary(shelf = [...files]) {
  const listed = Promise.withResolvers<void>()
  server.use(
    http.get('*/api/artifacts', ({ request }) => {
      const q = new URL(request.url).searchParams.get('q') ?? ''
      const items = shelf.filter((item) => item.display_name.includes(q))
      return HttpResponse.json({ items, next_cursor: null, has_more: false })
    }),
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
    http.patch('*/api/artifacts/:id', () => HttpResponse.json({})),
    http.get('*/api/artifacts/:id/content', () =>
      HttpResponse.json({ text: '<h1>봄 축제</h1>', truncated: false }),
    ),
    http.get('*/api/artifacts/:id/versions', async ({ params }) => {
      await listed.promise
      const current = shelf.find((item) => item.id === params.id) ?? shelf[0]
      const { display_name, artifact_kind, version_number } = current
      const items = Array.from({ length: version_number }, (_, i) =>
        file(display_name, artifact_kind, version_number - i),
      )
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
        editors: {
          html: { edit: true, operations: ['direct_edit'], max_bytes: 500 },
          hwpx: { edit: true, operations: ['field_edit'], max_bytes: 500 },
        },
      }),
    ),
    http.get('*/api/artifacts/:id/edit-fields', ({ request }) =>
      HttpResponse.json({
        version_id: new URL(request.url).searchParams.get('version_id'),
        fields: [{ index: 0, kind: 'cell', table: 1, row: 1, column: 1, value: '서울' }],
      }),
    ),
    http.post('*/api/artifacts/:id/field-proposals', async ({ request }) =>
      HttpResponse.json({ ...Object(await request.json()), proposal_id: 'p1' }),
    ),
    http.post('*/api/artifacts/:id/proposals/p1/commit', ({ params }) => {
      const index = shelf.findIndex((item) => item.id === params.id)
      const { display_name, artifact_kind, version_number } = shelf[index]
      shelf[index] = file(display_name, artifact_kind, version_number + 1)
      const { id, version_id } = shelf[index]
      return HttpResponse.json({ artifact_id: id, version_id, version_number: version_number + 1 })
    }),
  )
  const user = userEvent.setup()
  render(<Visits />)
  const open = async (label: string) =>
    user.click(await screen.findByRole('button', { name: new RegExp('^' + label) }))
  return { user, open, shelf, showVersions: listed.resolve }
}

type User = ReturnType<typeof renderLibrary>['user']

async function openLibrary(name: string, shelf?: ArtifactSummary[]) {
  const library = renderLibrary(shelf)
  await library.open(name)
  return library
}

async function openOlderVersion(user: User) {
  await user.selectOptions(await screen.findByLabelText('문서 버전'), 'v1')
  await screen.findByRole('button', { name: '이 버전 복원' })
}

async function saveField(user: User) {
  await user.click(await screen.findByText('문서 도구'))
  await user.click(screen.getByRole('button', { name: '항목 편집' }))
  await user.type(await screen.findByDisplayValue('서울'), '역')
  await user.click(screen.getByRole('button', { name: '변경 검토' }))
  await user.click(await screen.findByRole('button', { name: '저장 확정' }))
  await waitFor(() => expect(screen.getByLabelText('문서 버전')).toHaveValue('v3'))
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
  vi.restoreAllMocks()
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

it('shows the version that was just saved after an older one was open', async () => {
  const { user, showVersions } = await openLibrary('form.hwpx')
  showVersions()
  await openOlderVersion(user)
  await user.selectOptions(screen.getByLabelText('문서 버전'), 'v2')

  await saveField(user)
  expect(screen.queryByRole('button', { name: '이 버전 복원' })).toBeNull()
})

it('opens the current version of a file that is chosen again', async () => {
  const { user, open, showVersions } = await openLibrary('form.hwpx')
  showVersions()
  await openOlderVersion(user)

  await open('visits.xlsx')
  await screen.findByRole('heading', { name: 'visits.xlsx' })
  await open('form.hwpx')
  await screen.findByRole('heading', { name: 'form.hwpx' })
  expect(await screen.findByLabelText('문서 버전')).toHaveValue('v2')
})

it('keeps the zoom and the page while a search still finds the file', async () => {
  const { user } = await openLibrary('form.hwpx')
  await user.click(await screen.findByRole('button', { name: '다음 페이지' }))
  await user.click(screen.getByRole('button', { name: '확대' }))
  const place = screen.getByText('2 / 3')

  await user.type(screen.getByLabelText('파일 검색'), 'form')
  await waitFor(() => expect(screen.queryByRole('button', { name: /^visits/ })).toBeNull())
  await screen.findByRole('button', { name: /^form/ })
  expect(screen.getByText('125%')).toBeVisible()
  expect(screen.getByText('2 / 3')).toBe(place)
})

it('leaves the open file on screen while the results are loading', async () => {
  await openLibrary('form.hwpx')
  const place = await screen.findByText('1 / 3')
  server.use(http.get('*/api/artifacts', () => delay('infinite')))

  fireEvent.change(screen.getByLabelText('파일 검색'), { target: { value: 'form' } })
  await waitFor(() => expect(screen.queryByRole('button', { name: /^form/ })).toBeNull())
  expect(screen.getByRole('heading', { name: 'form.hwpx' })).toBeVisible()
  expect(place).toBeVisible()
})

it('keeps the zoom and the page while a Korean search word is being typed', async () => {
  const { user } = await openLibrary('봄 축제.hwpx', [
    file('보고서.xlsx', 'data'),
    file('봄 축제.hwpx', 'document'),
  ])
  await user.click(await screen.findByRole('button', { name: '다음 페이지' }))
  await user.click(screen.getByRole('button', { name: '확대' }))
  const place = screen.getByText('2 / 3')

  const search = screen.getByLabelText('파일 검색')
  fireEvent.change(search, { target: { value: 'ㅂ' } })
  await screen.findByText('조건에 맞는 파일이 없습니다.')
  expect(place).not.toBeVisible()
  fireEvent.change(search, { target: { value: '보' } })
  expect(await screen.findByRole('heading', { name: '보고서.xlsx' })).toBeVisible()
  expect(place).not.toBeVisible()
  fireEvent.change(search, { target: { value: '봄' } })
  expect(await screen.findByRole('heading', { name: '봄 축제.hwpx' })).toBeVisible()

  expect(screen.getByText('125%')).toBeVisible()
  expect(screen.getByText('2 / 3')).toBe(place)
  expect(place).toBeVisible()
})

it('returns to the open file when a search finds it again next to another one', async () => {
  renderLibrary([file('봄 축제.hwpx', 'document'), file('보고서 봄.hwpx', 'document')])
  const place = await screen.findByText('1 / 3')

  const search = screen.getByLabelText('파일 검색')
  fireEvent.change(search, { target: { value: '보' } })
  await screen.findByRole('heading', { name: '보고서 봄.hwpx' })
  fireEvent.change(search, { target: { value: '봄' } })
  await screen.findByRole('button', { name: /^봄 축제/ })
  expect(screen.getByRole('heading', { name: '봄 축제.hwpx' })).toBeVisible()
  expect(screen.getByText('1 / 3')).toBe(place)
})

it.each([
  { name: 'an older version', version: 'v1', change: openOlderVersion },
  { name: 'the version just saved', version: 'v3', change: saveField },
])('returns to the zoom and the page in $name when a search is cleared', async (sample) => {
  const { user, showVersions } = await openLibrary('form.hwpx')
  showVersions()
  await sample.change(user)
  await user.click(await screen.findByRole('button', { name: '다음 페이지' }))
  await user.click(screen.getByRole('button', { name: '확대' }))
  const place = screen.getByText('2 / 3')

  const search = screen.getByLabelText('파일 검색')
  await user.type(search, 'visits')
  await screen.findByRole('heading', { name: 'visits.xlsx' })
  await user.clear(search)
  await screen.findByRole('heading', { name: 'form.hwpx' })
  expect(screen.getByLabelText('문서 버전')).toHaveValue(sample.version)
  expect(screen.getByText('125%')).toBeVisible()
  expect(screen.getByText('2 / 3')).toBe(place)
})

it('keeps a file that a search showed once it has been used', async () => {
  const { user } = await openLibrary('form.hwpx')
  await user.click(await screen.findByRole('button', { name: '확대' }))

  const search = screen.getByLabelText('파일 검색')
  await user.type(search, 'visits')
  await user.click(await screen.findByRole('button', { name: '방문' }))
  expect(screen.getByText('100%')).toBeVisible()
  await user.click(screen.getByRole('button', { name: '확대' }))
  const place = screen.getByText('108명')

  await user.clear(search)
  await screen.findByRole('button', { name: /^form/ })
  expect(screen.getByText('125%')).toBeVisible()
  expect(screen.getByText('108명')).toBe(place)
})

it('keeps a file that a search showed once an older version of it is open', async () => {
  const { user, showVersions } = await openLibrary('form.hwpx')
  showVersions()
  const search = screen.getByLabelText('파일 검색')
  await user.type(search, 'visits')
  await screen.findByRole('heading', { name: 'visits.xlsx' })
  const version = await screen.findByRole('combobox', { name: '문서 버전' })
  fireEvent.change(version, { target: { value: 'v1' } })

  await user.clear(search)
  await screen.findByRole('button', { name: /^form/ })
  expect(screen.getByRole('heading', { name: 'visits.xlsx' })).toBeVisible()
  expect(screen.getByRole('combobox', { name: '문서 버전' })).toHaveValue('v1')
})

it('stops a recording that a search leaves out', async () => {
  const { user } = await openLibrary('회의 녹음.mp3', [
    { ...file('회의 녹음.mp3', 'audio'), mime_type: 'audio/mpeg' },
    file('form.hwpx', 'document'),
  ])
  await screen.findByLabelText('회의 녹음.mp3')
  await user.type(screen.getByLabelText('파일 검색'), 'form')
  await screen.findByRole('heading', { name: 'form.hwpx' })
  expect(screen.queryByLabelText('회의 녹음.mp3')).toBeNull()
})

it('keeps showing the same file when a newer one is added to the list', async () => {
  const { user, shelf } = renderLibrary([file('form.hwpx', 'document')])
  await user.click(await screen.findByRole('button', { name: '다음 페이지' }))
  await user.click(screen.getByRole('button', { name: '확대' }))
  const place = screen.getByText('2 / 3')

  shelf.unshift(file('visits.xlsx', 'data'))
  await user.click(screen.getByRole('button', { name: '즐겨찾기' }))
  await screen.findByRole('button', { name: /^visits/ })
  expect(screen.getByRole('heading', { name: 'form.hwpx' })).toBeVisible()
  expect(screen.getByText('125%')).toBeVisible()
  expect(screen.getByText('2 / 3')).toBe(place)
})

it('keeps showing the file that a search found when a newer one joins the results', async () => {
  const { user, shelf } = await openLibrary('form.hwpx')
  await user.type(screen.getByLabelText('파일 검색'), 'visits')
  await screen.findByRole('heading', { name: 'visits.xlsx' })

  shelf.unshift(file('visits-new.xlsx', 'data'))
  await user.click(screen.getByRole('button', { name: '즐겨찾기' }))
  await screen.findByRole('button', { name: /^visits-new/ })
  expect(screen.getByRole('heading', { name: 'visits.xlsx' })).toBeVisible()
})

it('starts with the newest file when the page is visited again', async () => {
  const { user, shelf } = renderLibrary([file('form.hwpx', 'document')])
  await screen.findByRole('heading', { name: 'form.hwpx' })
  const leaveOrReturn = screen.getByRole('button', { name: '다른 화면' })
  await user.click(leaveOrReturn)
  shelf.unshift(file('visits.xlsx', 'data'))
  vi.spyOn(Date, 'now').mockReturnValue(Date.now() + 60_000)

  await user.click(leaveOrReturn)
  await screen.findByRole('button', { name: /^visits/ })
  expect(screen.getByRole('heading', { name: 'visits.xlsx' })).toBeVisible()
})

describe('saving a copy', () => {
  const copy = file('copy.hwpx', 'document', 1)
  async function saveCopy(listed: boolean) {
    const library = await openLibrary('form.hwpx')
    const { user, shelf, showVersions } = library
    server.use(
      http.post('*/api/artifacts/:id/proposals', async ({ request }) =>
        HttpResponse.json({ ...Object(await request.json()), proposal_id: 'p2' }),
      ),
      http.post('*/api/artifacts/:id/proposals/p2/commit', () => {
        if (listed) shelf.unshift(copy)
        return HttpResponse.json({ artifact_id: 'copy', version_id: 'v1', version_number: 1 })
      }),
    )
    showVersions()
    await user.click(await screen.findByRole('button', { name: '사본 만들기' }))
    await user.click(await screen.findByRole('button', { name: '저장 확정' }))
    return library
  }

  it('opens the copy', async () => {
    await saveCopy(true)
    expect(await screen.findByRole('heading', { name: 'copy.hwpx' })).toBeVisible()
  })

  it('stays with the original while the copy is not listed, and for good once it is used', async () => {
    const { user, shelf } = await saveCopy(false)
    await waitFor(() => expect(screen.getByRole('button', { name: '사본 만들기' })).toBeEnabled())
    expect(screen.getByRole('heading', { name: 'form.hwpx' })).toBeVisible()

    await user.click(screen.getByRole('button', { name: '확대' }))
    shelf.unshift(copy)
    await user.click(screen.getByRole('button', { name: '즐겨찾기' }))
    await screen.findByRole('button', { name: /^copy/ })
    expect(screen.getByRole('heading', { name: 'form.hwpx' })).toBeVisible()
    expect(screen.getByText('125%')).toBeVisible()
  })

  it('returns to the original when the copy is not listed and a search is cleared', async () => {
    const { user } = await saveCopy(false)
    await waitFor(() => expect(screen.getByRole('button', { name: '사본 만들기' })).toBeEnabled())
    const search = screen.getByLabelText('파일 검색')
    await user.type(search, 'visits')
    await screen.findByRole('heading', { name: 'visits.xlsx' })

    await user.clear(search)
    await screen.findByRole('button', { name: /^form/ })
    expect(screen.getByRole('heading', { name: 'form.hwpx' })).toBeVisible()
  })
})
