import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterAll, expect, it, vi } from 'vitest'
import { PreviewPageHost, PreviewPageScope } from '../use-preview-page'
import { usePptxViewer } from '../use-pptx-viewer'

const slides = vi.hoisted(() => {
  vi.stubEnv('NEXT_PUBLIC_MOLDY_SLIDES', 'true')
  return { load: vi.fn(), goToSlide: vi.fn(), destroy: vi.fn() }
})
afterAll(() => vi.unstubAllEnvs())
vi.mock('@/lib/api/slide-preview', () => ({ startSlideViewer: () => slides }))

function Deck({ bytes }: { bytes: ArrayBuffer }) {
  const { canvasRef, frameRef, slideIndex, slideCount, isRendering, goToSlide } =
    usePptxViewer(bytes)
  return (
    <>
      <iframe title="test" ref={frameRef} />
      <canvas role="img" aria-label="발표 자료" ref={canvasRef} />
      <button
        type="button"
        aria-label="7장으로 이동"
        disabled={isRendering}
        onClick={() => void goToSlide(6)}
      >
        {slideIndex + 1} / {slideCount}
      </button>
    </>
  )
}

it('keeps the current slide across approval refreshes and clamps only when the deck shrinks', async () => {
  slides.load.mockResolvedValue(8)
  const view = (file: string) => (
    <PreviewPageHost>
      <PreviewPageScope key={file} documentKey={file}>
        <Deck bytes={new ArrayBuffer(2)} />
      </PreviewPageScope>
    </PreviewPageHost>
  )
  const { rerender } = render(view('a'))
  fireEvent.click(await screen.findByText('1 / 8'))
  await screen.findByText('7 / 8')
  expect(slides.load).toHaveBeenCalledTimes(1)
  rerender(view('a'))
  await waitFor(() => expect(screen.getByRole('button')).toBeEnabled())
  expect(screen.getByRole('button')).toHaveTextContent('7 / 8')
  expect(slides.load).toHaveBeenLastCalledWith(6)
  expect(slides.goToSlide).toHaveBeenCalledTimes(1)
  slides.load.mockResolvedValue(4)
  rerender(view('a'))
  await screen.findByText('4 / 4')
  rerender(view('b'))
  await screen.findByText('1 / 4')
  expect(slides.load).toHaveBeenLastCalledWith(0)
})

const builtin = vi.hoisted(() => ({
  loadFile: vi.fn(),
  renderSlide: vi.fn(),
  getSlideCount: () => 2,
  destroy: vi.fn(),
}))
vi.mock('pptxviewjs', () => ({
  PPTXViewer: class {
    loadFile = builtin.loadFile
    renderSlide = builtin.renderSlide
    getSlideCount = builtin.getSlideCount
    destroy = builtin.destroy
  },
}))

it('uses the built-in viewer if the isolated viewer fails its integrity check', async () => {
  slides.load.mockRejectedValueOnce(new Error('Viewer mismatch'))
  const bytes = new ArrayBuffer(1)
  render(
    <PreviewPageHost>
      <PreviewPageScope documentKey="fallback">
        <Deck bytes={bytes} />
      </PreviewPageScope>
    </PreviewPageHost>,
  )
  await screen.findByText('1 / 2')
  expect(builtin.loadFile).toHaveBeenCalledWith(bytes)
  expect(builtin.renderSlide).toHaveBeenCalledWith(0, screen.getByRole('img'))
})
