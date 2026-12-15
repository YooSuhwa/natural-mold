import { PreviewPageScope } from '@/lib/hooks/use-preview-page'
import { expect, it, vi } from 'vitest'
import * as Xlsx from 'xlsx'
import { render, screen, userEvent } from '../../../../../tests/test-utils'
import { XlsxPreview } from '../providers/xlsx-preview'
import type { ArtifactPreviewProps } from '../preview-registry'

const data = vi.hoisted(() => ({ data: undefined as ArrayBuffer | undefined, isLoading: false }))
vi.mock('../providers/use-artifact-binary', () => ({ useArtifactArrayBuffer: () => data }))
const props = {
  artifact: { id: 'a', display_name: '분석.xlsx', version_id: '1' },
} as ArtifactPreviewProps

function file(fake: string, merge = 'A1:B1') {
  const sheet = Xlsx.utils.aoa_to_sheet([
    ['제목', fake],
    ['지역', '방문'],
    ['제주', 50],
  ])
  sheet['!merges'] = [Xlsx.utils.decode_range(merge)]
  const workbook = Xlsx.utils.book_new()
  Xlsx.utils.book_append_sheet(workbook, sheet, '분석')
  data.data = Xlsx.write(workbook, { type: 'array', bookType: 'xlsx' })
}
it('preserves the width of merged titles and aligns numeric values', async () => {
  file('')
  render(<XlsxPreview {...props} />)
  const heading = (await screen.findByText('제목')).closest('td')
  expect(heading).toHaveAttribute('colspan', '2')
  expect(screen.getByText('50').closest('td')).toHaveStyle({ textAlign: 'right' })
})
it('keeps the restored scroll offset independent of rows reflowing while the rail expands', async () => {
  file('')
  render(<XlsxPreview {...props} />)
  const sheet = (await screen.findByText('제목')).closest('[data-slot="sheet-scroll"]')
  expect(sheet).toHaveClass('[overflow-anchor:none]')
})
it('does not conceal content behind an invalid merged title', async () => {
  file('두 번째 열')
  render(<XlsxPreview {...props} />)
  expect(await screen.findByText('두 번째 열')).toBeVisible()
  expect(screen.getByText('제목').closest('td')).not.toHaveAttribute('colspan', '2')
})

it('ignores merges extending beyond the preview instead of losing every cell', async () => {
  file('', 'B3:D5')
  render(<XlsxPreview {...props} />)
  expect(await screen.findByText('제주')).toBeVisible()
  expect(screen.getByText('50').closest('td')).not.toHaveAttribute('rowspan', '3')
})

it('preserves blank rows, cell coordinates, merged headers and formula text', async () => {
  const sheet = Xlsx.utils.aoa_to_sheet([
    ['좌석 현황'],
    [],
    ['예약', '좌석', '예약률'],
    [74, 120, { t: 'n', v: 74 / 120, f: 'A4/B4' }],
  ])
  sheet['!merges'] = [Xlsx.utils.decode_range('A1:C1')]
  const workbook = Xlsx.utils.book_new()
  Xlsx.utils.book_append_sheet(workbook, sheet, '분석')
  data.data = Xlsx.write(workbook, { type: 'array', bookType: 'xlsx' })
  render(<XlsxPreview {...props} />)
  expect((await screen.findByText('좌석 현황')).closest('td')).toHaveAttribute('colspan', '3')
  expect(screen.getByRole('columnheader', { name: 'C' })).toBeVisible()
  expect(screen.getByRole('rowheader', { name: '4' }).parentElement).toHaveTextContent('74')
  expect(screen.getByTitle('C4 · =A4/B4')).toBeVisible()
})

it('renders won prices, negative values and formula totals in the saved number format', async () => {
  const z = '₩#,##0;(₩#,##0);"-"'
  const sheet = Xlsx.utils.aoa_to_sheet([
    [
      { t: 'n', v: 89000, z },
      { t: 'n', v: -89000, z },
      { t: 'n', v: 0, z },
    ],
    [{ t: 'n', v: 19758000, f: 'A1*222', z }, 89000],
  ])
  const workbook = Xlsx.utils.book_new()
  Xlsx.utils.book_append_sheet(workbook, sheet, '실적')
  data.data = Xlsx.write(workbook, { type: 'array', bookType: 'xlsx' })
  render(<XlsxPreview {...props} />)
  expect(await screen.findByText('₩89,000')).toBeVisible()
  expect(screen.getByText('(₩89,000)')).toBeVisible()
  expect(screen.getByText('-')).toBeVisible()
  expect(screen.getByTitle('A2 · =A1*222')).toHaveTextContent('₩19,758,000')
  expect(screen.getByText('89000')).toBeVisible()
})

it('follows the active worksheet and zoom only for revisions of the same document', async () => {
  const view = (id: string, version_id: string, value: string) => {
    const workbook = Xlsx.utils.book_new()
    Xlsx.utils.book_append_sheet(workbook, Xlsx.utils.aoa_to_sheet([['개요']]), '요약')
    Xlsx.utils.book_append_sheet(workbook, Xlsx.utils.aoa_to_sheet([[value]]), '매출')
    data.data = Xlsx.write(workbook, { type: 'array', bookType: 'xlsx' })
    return (
      <PreviewPageScope key={id} documentKey={id}>
        <XlsxPreview {...props} artifact={{ ...props.artifact, id, version_id }} />
      </PreviewPageScope>
    )
  }
  const user = userEvent.setup()
  const { rerender } = render(view('x', '1', '74명'))
  await user.click(await screen.findByRole('button', { name: '매출' }))
  await user.click(screen.getByRole('button', { name: '확대' }))
  expect(screen.getByText('74명')).toBeVisible()
  const table = screen.getByRole('table')
  const next = view('x', '2', '108명')
  const bytes = data.data
  data.data = undefined
  data.isLoading = true
  rerender(next)
  const busy = table.closest('[aria-busy="true"]')
  data.isLoading = false
  data.data = bytes
  expect(busy).toBeInTheDocument()
  rerender(view('x', '2', '108명'))
  expect(await screen.findByText('108명')).toBeVisible()
  expect(screen.getByRole('table')).toBe(table)
  expect(screen.getByText('125%')).toBeVisible()
  rerender(view('y', '2', '108명'))
  expect(await screen.findByText('개요')).toBeVisible()
  expect(screen.getByText('100%')).toBeVisible()
})

it('shows Korean weekday and won formats from a saved analysis sheet', async () => {
  const won = '₩#,##0;-₩#,##0;"-"'
  const sheet = Xlsx.utils.aoa_to_sheet([
    [
      { t: 'n', v: 46395, z: '[$-412]yyyy-mm-dd (aaa)' },
      { t: 'n', v: 46395, z: '[$-0412]m/d aaaa' },
      { t: 'n', v: 89000, z: won },
      { t: 'n', v: -89000, z: won },
      { t: 'n', v: 46395, z: '[$-ko-KR]m"월" d"일" (aaa)' },
      { t: 'n', v: 46402, z: '[$-ko-KR]yyyy"년" m"월" d"일" aaaa' },
      { t: 'n', v: 46395, z: '[$-ko-KR]m/d "(aaa)"' },
      { t: 'n', v: 46402, z: 'yyyy-mm-dd (aaa)' },
      { t: 'n', v: 46402, z: 'm/d aaaa' },
      { t: 'n', v: 46402, z: 'm/d "(aaa)"' },
      { t: 'n', v: 46402, z: '[$-409]m/d (aaa)' },
    ],
    [{ t: 'n', v: 61232000, f: 'C1*688', z: won }, 'aaa', '₩#,##0'],
  ])
  const workbook = Xlsx.utils.book_new()
  Xlsx.utils.book_append_sheet(workbook, sheet, '예약')
  data.data = Xlsx.write(workbook, { type: 'array', bookType: 'xlsx' })
  render(<XlsxPreview {...props} />)
  expect(await screen.findByText('2027-01-08 (금)')).toBeVisible()
  expect(screen.getByText('1/8 금요일')).toBeVisible()
  expect(screen.getByText('1월 8일 (금)')).toBeVisible()
  expect(screen.getByText('2027년 1월 15일 금요일')).toBeVisible()
  expect(screen.getByText('1/8 (aaa)')).toBeVisible()
  expect(screen.getByText('2027-01-15 (금)')).toBeVisible()
  expect(screen.getByText('1/15 금요일')).toBeVisible()
  expect(screen.getAllByText('1/15 (aaa)')).toHaveLength(2)
  expect(screen.getByText('₩89,000')).toBeVisible()
  expect(screen.getByText('-₩89,000')).toBeVisible()
  expect(screen.getByTitle('A2 · =C1*688')).toHaveTextContent('₩61,232,000')
  expect(screen.getByText('aaa')).toBeVisible()
  expect(screen.getByText('₩#,##0')).toBeVisible()
})

it('uses the workbook column widths from the first visible column with a safe upper bound', async () => {
  const sheet = Xlsx.utils.sheet_add_aoa(
    {},
    [
      ['Title', 'Rate'],
      ['Q1', 0.71],
    ],
    { origin: 'B1' },
  )
  sheet['!ref'] = 'B1:C2'
  sheet['!cols'] = [{ wpx: 30 }, { wpx: 90 }, { wpx: 1400 }]
  const workbook = Xlsx.utils.book_new()
  Xlsx.utils.book_append_sheet(workbook, sheet, 'Data')
  data.data = Xlsx.write(workbook, { type: 'array', bookType: 'xlsx' })
  render(<XlsxPreview {...props} />)
  expect(await screen.findByRole('columnheader', { name: 'B' })).toHaveStyle({ minWidth: '90px' })
  expect(screen.getByRole('columnheader', { name: 'C' })).toHaveStyle({ minWidth: '256px' })
  expect(screen.getByTitle('B1')).toHaveTextContent('Title')
  expect(screen.getByTitle('C2')).toHaveTextContent('0.71')
  expect(screen.getByTitle('B1')).not.toHaveAttribute('colspan')
})
