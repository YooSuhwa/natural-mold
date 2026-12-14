import { expect, it, vi } from 'vitest'
import * as Xlsx from 'xlsx'
import { render, screen } from '../../../../../tests/test-utils'
import { XlsxPreview } from '../providers/xlsx-preview'
import type { ArtifactPreviewProps } from '../preview-registry'

const data = vi.hoisted(() => ({ data: undefined as ArrayBuffer | undefined }))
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
