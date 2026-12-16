import { useEffect, useEffectEvent, useRef, useState } from 'react'
import { startSlideViewer } from '@/lib/api/slide-preview'
import { usePreviewPage } from './use-preview-page'

const installed = process.env.NEXT_PUBLIC_MOLDY_SLIDES === 'true'
type Viewer = import('pptxviewjs').PPTXViewer | ReturnType<typeof startSlideViewer>

export function usePptxViewer(bytes: ArrayBuffer | undefined) {
  const [failed, setFailed] = useState<ArrayBuffer>()
  const isolated = installed && failed !== bytes
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const frameRef = useRef<HTMLIFrameElement | null>(null)
  const viewerRef = useRef<Viewer | null>(null)
  const [slideIndex, setSlideIndex] = usePreviewPage()
  const currentSlide = useEffectEvent(() => slideIndex)
  const [slideCount, setSlideCount] = useState(0)
  const [renderError, setRenderError] = useState<string | null>(null)
  const [isRendering, setIsRendering] = useState(false)

  useEffect(() => {
    if (!bytes || !canvasRef.current) return
    const openingSlide = Math.max(0, currentSlide())
    let cancelled = false
    let viewer: Viewer | null = null
    void (async () => {
      try {
        setIsRendering(true)
        setRenderError(null)
        if (isolated) {
          if (!frameRef.current || !canvasRef.current) throw Error('No slide surface')
          viewer = startSlideViewer(frameRef.current, bytes, canvasRef.current)
          const total = await viewer.load(openingSlide)
          if (cancelled) return
          const index = Math.min(openingSlide, total - 1)
          viewerRef.current = viewer
          setSlideIndex(index)
          setSlideCount(total)
          return
        }
        const { PPTXViewer } = await import('pptxviewjs')
        if (cancelled || !canvasRef.current) return
        viewer = new PPTXViewer({
          canvas: canvasRef.current,
          autoExposeGlobals: true,
          autoChartRerenderDelayMs: 0,
          autoRenderFirstSlide: false,
          enableThumbnails: false,
        })
        await viewer.loadFile(bytes)
        if (cancelled) {
          return
        }
        viewerRef.current = viewer
        const total = Math.max(1, viewer.getSlideCount())
        setSlideCount(total)
        const index = Math.min(openingSlide, total - 1)
        setSlideIndex(index)
        await viewer.renderSlide(index, canvasRef.current)
      } catch (error) {
        if (cancelled) return
        if (isolated) setFailed(bytes)
        else setRenderError(error instanceof Error ? error.message : String(error))
      } finally {
        if (!cancelled) setIsRendering(false)
      }
    })()
    return () => {
      cancelled = true
      viewer?.destroy()
      if (viewerRef.current === viewer) viewerRef.current = null
    }
  }, [bytes, isolated, setSlideIndex])

  async function goToSlide(nextIndex: number) {
    if (!canvasRef.current || !viewerRef.current) return
    const current = viewerRef.current
    const safeIndex = Math.max(0, Math.min((slideCount || 1) - 1, nextIndex))
    setIsRendering(true)
    try {
      await current.goToSlide(safeIndex, canvasRef.current)
      if (current === viewerRef.current) setSlideIndex(safeIndex)
    } catch (error) {
      if (current === viewerRef.current)
        setRenderError(error instanceof Error ? error.message : String(error))
    } finally {
      if (current === viewerRef.current) setIsRendering(false)
    }
  }

  return {
    isolated,
    canvasRef,
    frameRef,
    slideIndex,
    slideCount,
    isRendering,
    goToSlide,
    renderError,
  }
}
