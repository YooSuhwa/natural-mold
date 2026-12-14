import { expect, it, vi } from 'vitest'
import { render, screen, userEvent } from '../../../../tests/test-utils'
import type { ArtifactSummary } from '@/lib/types'
import { FieldEditor } from '../field-editor'

const { apiFetch } = vi.hoisted(() => ({ apiFetch: vi.fn() }))
vi.mock('@/lib/chat/use-document-uploads', () => ({
  useDocumentCapabilities: () => ({
    data: {
      revisions: true,
      editor_protocol: 1,
      editors: Object.fromEntries(
        ['hwpx', 'xlsx', 'pptx'].map((ext) => [
          ext,
          { operations: ['field_edit'], max_bytes: 500 },
        ]),
      ),
    },
  }),
}))
vi.mock('@/lib/api/client', async (orig) => ({
  ...(await orig<typeof import('@/lib/api/client')>()),
  apiFetch,
}))

async function open(ext: string, fields: object[]) {
  apiFetch.mockReset().mockResolvedValueOnce({ sha256: 'same', version_id: 'vid', fields })
  const artifact = {
    id: 'a',
    conversation_id: 'c',
    extension: ext,
    version_id: 'vid',
    display_name: '분석.' + ext,
    size_bytes: 400,
    sha256: 'same',
  } as ArtifactSummary
  const user = userEvent.setup()
  render(<FieldEditor artifact={artifact} target="c" />)
  await user.click(screen.getByRole('button', { name: '항목 편집' }))
  await screen.findByRole('dialog')
  return user
}

it('keeps a changed cell in the review when a new search hides it', async () => {
  const user = await open('xlsx', [
    { kind: 'total', index: 0, sheet: '분석', value: 'off' },
    ...Array.from({ length: 10 }, (_, i) => ({
      index: i + 1,
      kind: 'number',
      sheet: '분석',
      address: 'B' + (i + 5),
      value: String(12 + i),
      label: i === 1 ? '대전 · 방문(명)' : '부산',
    })),
  ])
  const field = screen.getByRole('searchbox')
  await user.type(field, '대전')
  const cell = screen.getByRole('textbox', { name: /B6.*대전/ })
  await user.clear(cell)
  await user.type(cell, '54')
  await user.clear(field)
  await user.type(field, '합계')
  await user.click(screen.getByRole('button', { name: '표시' }))
  apiFetch.mockImplementationOnce((_url, { body }) => {
    const args = JSON.parse(body)
    return { ...args, digest: 'draft' }
  })
  await user.click(screen.getByRole('button', { name: /검토/ }))
  expect((await screen.findByText('54')).tagName).toBe('STRONG')
  expect(screen.getByText('숨김')).toBeVisible()
  expect(screen.queryByText('off')).toBeNull()
  expect(JSON.parse(apiFetch.mock.calls[1][1].body).changes).toEqual([
    { index: 0, before: 'off', after: 'on' },
    { index: 2, before: '13', after: '54' },
  ])
})
it('addresses a table alignment by page and offers supported values only', async () => {
  const user = await open('hwpx', [
    {
      index: 8,
      kind: 'alignment',
      table: 2,
      page: 3,
      label: '기간 · 방문',
      value: 'LEFT',
      options: ['LEFT', 'CENTER'],
    },
    { index: 0, kind: 'cell', page: 2, table: 1, row: 2, column: 3, value: '방문' },
  ])
  expect(screen.getByText(/3쪽.*표 2.*정렬/)).toBeVisible()
  expect(screen.getByRole('textbox', { name: /2쪽.*표 1.*2행 3열/ })).toBeVisible()
  expect(screen.queryByText('오른쪽')).toBeNull()
  const center = screen.getByRole('button', { name: '가운데' })
  await user.click(center)
  expect(center).toHaveAttribute('aria-pressed', 'true')
})
it('distinguishes identical slide titles and permits a keyboard search', async () => {
  const user = await open(
    'pptx',
    Array.from({ length: 10 }, (_, i) => ({
      index: i,
      kind: 'slide',
      role: 'title',
      slide: i + 1,
      run: 3,
      value: '방문 지표',
    })),
  )
  const search = screen.getByRole('searchbox')
  await user.type(search, '3 제목')
  expect(screen.getAllByRole('textbox')).toHaveLength(1)
  expect(screen.getByRole('textbox', { name: '슬라이드 3 · 제목' })).toBeVisible()
  await user.type(search, '8')
  expect(screen.getByRole('status')).toHaveTextContent('일치하는')
})

it.each([
  ['slide', 'pptx', '버스', '충전기', '2자'],
  ['cell', 'hwpx', '서울', '가'.repeat(46), '45자'],
])(
  'preserves pasted %s text and explains when it cannot be saved',
  async (kind, ext, value, pasted, bound) => {
    const user = await open(ext, [
      { index: 1, kind, role: 'title', slide: 1, page: 1, table: 1, row: 1, column: 1, value },
    ])
    const input = screen.getByRole('textbox')
    await user.clear(input)
    await user.paste(pasted)
    expect(input).toHaveValue(pasted)
    expect(screen.getByRole('alert')).toHaveTextContent(bound)
    const review = screen.getByRole('button', { name: '변경 검토' })
    expect(review).toBeDisabled()
    await user.clear(input)
    await user.paste('제주')
    expect(review).toBeEnabled()
    expect(screen.queryByRole('alert')).toBeNull()
  },
)

it('edits only the report paragraph named by its page and role and rejects invalid input', async () => {
  const user = await open('hwpx', [
    {
      kind: 'paragraph',
      index: 8,
      page: 1,
      role: 'summary',
      value: '방문객이 많습니다.',
      limit: 86,
    },
    {
      kind: 'paragraph',
      index: 9,
      page: 2,
      role: 'insight',
      value: '방문객이 많습니다.',
      limit: 86,
    },
  ])
  const entry = screen.getByRole('textbox', { name: '1쪽 · 표지 요약' })
  await user.clear(entry)
  const review = screen.getByRole('button', { name: '변경 검토' })
  expect(review).toBeDisabled()
  await user.paste('가'.repeat(87))
  expect(review).toBeDisabled()
  expect(screen.getByRole('alert')).toHaveTextContent('86자')
  await user.clear(entry)
  await user.paste('하루 평균 44명이 방문했습니다.')
  expect(review).toBeEnabled()
  expect(screen.getByRole('textbox', { name: '2쪽 · 분석 요약' })).toHaveValue('방문객이 많습니다.')
})
