import { fireEvent } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import type { ArtifactSummary } from '@/lib/types'
import { DocumentEditorHost, DocumentPanel } from '@/components/artifacts/document-panel'
import { render, screen, userEvent, waitFor } from '../../../../../tests/test-utils'
import { HangulPages } from '../providers/hwp-preview'

vi.mock('@/components/artifacts/convert-document', () => ({ ConvertDocument: () => null }))
vi.mock('@/components/artifacts/field-editor', () => ({
  FieldEditor: () => null,
  FieldEditorHost: ({ children }: { children: import('react').ReactNode }) => children,
}))
vi.mock('@rhwp/core', () => ({
  default: async () => {},
  HwpDocument: class {
    constructor(private doc: Uint8Array) {}
    pageCount() {
      return this.doc[0]
    }
    renderPageSvg(index: number) {
      return '<svg>' + index + '</svg>'
    }
    setDpi() {}
    free() {}
  },
}))

it('reopens the same page on save, clamps shorter versions and resets for a different artifact', async () => {
  vi.stubGlobal(
    'URL',
    class extends URL {
      static createObjectURL() {
        return 'blob:doc'
      }
      static revokeObjectURL() {}
    },
  )
  const user = userEvent.setup()
  vi.stubGlobal('measureTextWidth', () => 1)
  const view = (id: string, version_id: string, length: number) => {
    const artifact = {
      id,
      version_id,
      extension: 'hwpx',
      conversation_id: 'c',
      display_name: '자료.hwpx',
    } as ArtifactSummary
    return (
      <DocumentEditorHost>
        <DocumentPanel key={version_id} artifact={artifact} target="c">
          <HangulPages
            key={id + version_id}
            title="자료"
            artifact={artifact}
            binary={{ data: new Uint8Array([length]).buffer, isLoading: false }}
          />
        </DocumentPanel>
      </DocumentEditorHost>
    )
  }
  try {
    const { rerender, container } = render(view('a', 'v1', 3))
    const page = () => {
      const node = container.querySelector<HTMLElement>('[data-hangul-page="3"]')
      if (!node?.parentElement) throw Error('missing page')
      return node
    }
    let height = 1000
    vi.spyOn(HTMLElement.prototype, 'offsetTop', 'get').mockImplementation(function (
      this: HTMLElement,
    ) {
      return (Number(this.dataset.hangulPage ?? 1) - 1) * height
    })
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(() => height)
    await screen.findByText('1 / 3')
    await user.click(screen.getByRole('button', { name: '다음 페이지' }))
    await user.click(screen.getByRole('button', { name: '다음 페이지' }))
    await screen.findByText('3 / 3')
    await user.click(screen.getByRole('button', { name: '확대' }))
    const viewport = page().parentElement
    if (!viewport) throw Error('missing viewport')
    Object.defineProperties(viewport, {
      clientHeight: { value: 500 },
      scrollHeight: { value: 3000 },
    })
    fireEvent.scroll(viewport, { target: { scrollTop: 2130 } })
    height = 1100
    fireEvent.scroll(viewport, { target: { scrollTop: 2330 } })
    height = 1000
    rerender(
      <DocumentEditorHost>
        <span>불러오는 중</span>
      </DocumentEditorHost>,
    )
    rerender(view('a', 'v2', 3))
    await waitFor(() => expect(screen.getByText('3 / 3')).toBeVisible())
    expect(screen.getByText('125%')).toBeVisible()
    await waitFor(() => expect(page().parentElement?.scrollTop).toBe(2130))
    await user.click(screen.getByRole('button', { name: '한 쪽에 맞추기' }))
    expect(screen.getByText('맞춤')).toBeVisible()
    expect(screen.getByText('3 / 3')).toBeVisible()
    rerender(view('a', 'v3', 2))
    await screen.findByText('2 / 2')
    expect(screen.getByRole('button', { name: '한 쪽에 맞추기' })).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    await user.click(screen.getByRole('button', { name: '확대' }))
    expect(screen.getByText('75%')).toBeVisible()
    rerender(view('b', 'v3', 4))
    await screen.findByText('1 / 4')
    expect(screen.getByText('100%')).toBeVisible()
  } finally {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  }
})
