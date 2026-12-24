import JSZip from 'jszip'
import { expect, it, vi } from 'vitest'
import { render, screen } from '../../../../../tests/test-utils'
import { DocxPreview } from '../providers/docx-preview'
import type { ArtifactPreviewProps } from '../preview-registry'

const files = vi.hoisted(() => new Map<string, ArrayBuffer>())
vi.mock('../providers/use-artifact-binary', () => ({
  useArtifactArrayBuffer: ({ id }: { id: string }) => ({ data: files.get(id), isLoading: false }),
}))

const word = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
const relation = (type: string, target: string) =>
  `<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/${type}" Target="${target}"/></Relationships>`

async function file(id: string, text: string, look: string) {
  const zip = new JSZip()
  zip.file('_rels/.rels', relation('officeDocument', 'word/document.xml'))
  zip.file('word/_rels/document.xml.rels', relation('styles', 'styles.xml'))
  zip.file(
    'word/styles.xml',
    `<w:styles ${word}><w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>${look}</w:style></w:styles>`,
  )
  zip.file(
    'word/document.xml',
    `<w:document ${word}><w:body><w:p><w:r><w:t>${text}</w:t></w:r></w:p></w:body></w:document>`,
  )
  files.set(id, await zip.generateAsync({ type: 'arraybuffer' }))
  return { artifact: { id, display_name: id + '.docx', version_id: id } } as ArtifactPreviewProps
}

it('shows each Word file in its own style when two are on the page', async () => {
  const report = await file(
    'report',
    '결과 보고',
    '<w:pPr><w:spacing w:after="400"/></w:pPr><w:rPr><w:color w:val="C00000"/></w:rPr>',
  )
  const letter = await file('letter', '가정통신문', '')
  render(
    <>
      <DocxPreview {...report} />
      <DocxPreview {...letter} />
    </>,
  )
  const styled = (await screen.findByText('결과 보고')).closest('p')
  const plain = (await screen.findByText('가정통신문')).closest('p')
  expect(styled).toHaveStyle('color: rgb(192, 0, 0); margin-bottom: 20pt')
  expect(plain).toHaveStyle('color: rgb(0, 0, 0); margin-bottom: 0pt')
})
