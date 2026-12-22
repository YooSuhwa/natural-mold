import { defaultAppearance } from '@moldy/moldy-character/appearance'
import {
  AVATAR_CAPTURE_LIMIT_MS,
  captureAvatar,
  captureTimedOut,
} from '@/lib/agents/avatar-capture'

const gate = vi.hoisted(() => ({ open: () => {} }))
const capture = vi.hoisted(() => vi.fn())

vi.mock('@moldy/moldy-character', async () => {
  await new Promise<void>((resolve) => {
    gate.open = resolve
  })
  return { CAPTURE_VERSION: 1, capture }
})

const look = defaultAppearance('agent-a')

afterEach(() => {
  vi.useRealTimers()
})

describe('captureAvatar', () => {
  it('counts a slow package import toward the 10 second limit', async () => {
    vi.useFakeTimers()
    const outcome = captureAvatar('agent-a', look).then(
      () => 'captured',
      (error: unknown) => (captureTimedOut(error) ? 'timeout' : 'failed'),
    )
    await vi.advanceTimersByTimeAsync(AVATAR_CAPTURE_LIMIT_MS - 1)
    let settled = false
    void outcome.then(() => (settled = true))
    await vi.advanceTimersByTimeAsync(0)
    expect(settled).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    expect(await outcome).toBe('timeout')
    expect(AVATAR_CAPTURE_LIMIT_MS).toBe(10_000)
    expect(capture).not.toHaveBeenCalled()
  })

  it('returns the image once the package is loaded', async () => {
    const image = new Blob(['png'], { type: 'image/png' })
    capture.mockResolvedValue([image])
    gate.open()
    await expect(captureAvatar('agent-a', look)).resolves.toEqual({ image, captureVersion: 1 })
    expect(capture).toHaveBeenCalledWith([{ id: 'agent-a', appearance: look }])
  })

  it('keeps other capture failures apart from timeouts', async () => {
    gate.open()
    capture.mockRejectedValue(
      Object.assign(new Error('lost'), { name: 'CaptureError', reason: 'context-lost' }),
    )
    const error = await captureAvatar('agent-a', look).catch((caught: unknown) => caught)
    expect(captureTimedOut(error)).toBe(false)
  })
})
