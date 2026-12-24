import { act } from '@testing-library/react'
import { toast } from 'sonner'
import { render, screen, userEvent, waitFor, within } from '../test-utils'
import { defaultAppearance } from '@moldy/moldy-character/appearance'
import { AgentAppearancePanel } from '@/app/agents/[agentId]/settings/_components/right-panel/agent-appearance-panel'
import { useAgent } from '@/lib/hooks/use-agents'
import {
  AVATAR_AGENT_ID,
  etagOf,
  startAvatarServer,
  type AvatarServerOptions,
} from '../mocks/agent-avatar-server'

const moldy = vi.hoisted(() => ({ version: 1, capture: vi.fn() }))
const gl = vi.hoisted(() => ({ available: true }))

vi.mock('@moldy/moldy-character', () => ({
  get CAPTURE_VERSION() {
    return moldy.version
  },
  capture: moldy.capture,
}))
vi.mock('@moldy/moldy-character/dress-up', () => import('../mocks/moldy-dress-up'))
vi.mock('@/lib/agents/avatar-capture', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/agents/avatar-capture')>()),
  supportsWebGL: () => gl.available,
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const SYNC_PENDING = '프로필 사진에 아직 이 외형이 담기지 않았어요.'
const LOOK_ONLY = '사진 만들기가 10초를 넘어 외형만 저장했어요.'
const STOPPED = '사진 만들기가 10초를 넘어 멈췄어요. 기존 이미지는 그대로예요.'
const STOPPED_WITHOUT_IMAGE = '사진 만들기가 10초를 넘어 멈췄어요.'
const PROTECTED = '외형은 오피스에서만 보여요. 지금 쓰는 이미지는 외형을 저장해도 바뀌지 않아요.'
const REGENERATE = '사진 다시 만들기'
const TIMEOUTS_KEY = `moldy.avatarRecaptureTimeouts.${AVATAR_AGENT_ID}`
const png = () => new Blob([new Uint8Array([137, 80, 78, 71])], { type: 'image/png' })

function captureError(reason: string) {
  return Object.assign(new Error(`Character capture failed: ${reason}`), {
    name: 'CaptureError',
    reason,
  })
}

function timesOut() {
  return new Promise<Blob[]>((_, reject) =>
    setTimeout(() => reject(captureError('timeout')), 10_000),
  )
}

function Harness() {
  const { data } = useAgent(AVATAR_AGENT_ID)
  if (!data) return null
  return <AgentAppearancePanel agentId={AVATAR_AGENT_ID} name="몰디" image={data} />
}

function renderPanel(options: AvatarServerOptions = {}) {
  const fake = startAvatarServer(options)
  const view = render(<Harness />)
  return { ...fake, view }
}

async function dressUpInApricot(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: '꾸미기' }))
  const dialog = await screen.findByRole('dialog', { name: '몰디 꾸미기' })
  await user.click(within(dialog).getByRole('radio', { name: '살구' }))
  return within(dialog)
}

async function saveApricot(user: ReturnType<typeof userEvent.setup>) {
  const dialog = await dressUpInApricot(user)
  await user.click(dialog.getByRole('button', { name: '저장' }))
  return dialog
}

const closed = () => waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())

async function settle() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 50))
  })
}

beforeAll(() => import('@/components/agent/dress-up/dress-up-dialog'))

beforeEach(() => {
  moldy.version = 1
  moldy.capture.mockReset()
  moldy.capture.mockImplementation(async () => [png()])
  vi.mocked(toast.success).mockClear()
  gl.available = true
  window.localStorage.clear()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('AgentAppearancePanel saving', () => {
  it('saves the look, then captures and uploads with the saved version and image ETag', async () => {
    let finish: (images: Blob[]) => void = () => {}
    moldy.capture.mockImplementation(
      () =>
        new Promise<Blob[]>((resolve) => {
          finish = resolve
        }),
    )
    const user = userEvent.setup()
    const { state } = renderPanel()
    const etag = etagOf(state.updatedAt)
    const dialog = await saveApricot(user)

    const busy = await dialog.findByRole('button', { name: '저장하는 중' })
    expect(busy).toHaveAttribute('aria-busy', 'true')
    expect(busy).toBeDisabled()
    await waitFor(() => expect(moldy.capture).toHaveBeenCalledTimes(1))
    expect(state.log).toEqual(['appearance'])
    expect(moldy.capture).toHaveBeenCalledWith([
      { id: AVATAR_AGENT_ID, appearance: expect.objectContaining({ tint: '#ffaf85' }) },
    ])

    await act(async () => finish([png()]))
    await waitFor(() => expect(state.uploads).toHaveLength(1))
    expect(state.log).toEqual(['appearance', 'image'])
    expect(state.uploads[0].get('appearance_version')).toBe('3')
    expect(state.uploads[0].get('capture_version')).toBe('1')
    expect(state.uploads[0].has('replace_generated')).toBe(false)
    expect(state.uploadHeaders[0]).toBe(etag)
    await closed()
    expect(toast.success).toHaveBeenCalledWith('외형을 저장했어요')
    await waitFor(() =>
      expect(screen.getByRole('img', { name: '몰디' }).getAttribute('src')).toContain(
        `v=${state.clock}`,
      ),
    )
    expect(screen.queryByText(SYNC_PENDING)).not.toBeInTheDocument()
  })

  it('skips the upload and keeps the look when the capture passes 10 seconds', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    moldy.capture.mockImplementation(timesOut)
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const { state } = renderPanel()
    await saveApricot(user)
    await waitFor(() => expect(moldy.capture).toHaveBeenCalledTimes(1))
    expect(screen.getByRole('dialog')).toBeInTheDocument()

    await act(() => vi.advanceTimersByTimeAsync(3_000))
    await closed()
    expect(await screen.findByRole('button', { name: '사진 만드는 중' })).toBeDisabled()
    expect(screen.queryByText(SYNC_PENDING)).not.toBeInTheDocument()

    await act(() => vi.advanceTimersByTimeAsync(7_000))
    expect(await screen.findByText(SYNC_PENDING)).toBeInTheDocument()
    expect(screen.getByText(LOOK_ONLY)).toBeInTheDocument()
    expect(state.version).toBe(3)
    expect(state.uploads).toHaveLength(0)
    expect(state.log).toEqual(['appearance'])
    expect(window.localStorage.length).toBe(0)
  })

  it.each([
    ['capture loses the WebGL context', () => Promise.reject(captureError('context-lost')), null],
    ['upload is turned off', async () => [png()], { status: 503, code: 'AVATAR_UPLOAD_DISABLED' }],
    ['upload fails', async () => [png()], { status: 500, code: 'AVATAR_REENCODE_FAILED' }],
  ])('keeps the previous image and asks for a photo sync when the %s', async (_, run, error) => {
    moldy.capture.mockImplementation(run)
    const user = userEvent.setup()
    const { state } = renderPanel()
    state.uploadError = error
    const before = (await screen.findByRole('img', { name: '몰디' })).getAttribute('src')
    await saveApricot(user)
    expect(await screen.findByText(SYNC_PENDING)).toBeInTheDocument()
    await closed()
    expect(state.version).toBe(3)
    expect(state.imageVersion).toBe(2)
    expect(screen.getByRole('img', { name: '몰디' }).getAttribute('src')).toBe(before)
    expect(screen.getByRole('button', { name: REGENERATE })).toBeInTheDocument()
  })

  it('saves only the look without WebGL', async () => {
    gl.available = false
    const user = userEvent.setup()
    const { state } = renderPanel()
    await saveApricot(user)
    expect(await screen.findByText(SYNC_PENDING)).toBeInTheDocument()
    expect(screen.getByText(/3D 그래픽을 지원하는 브라우저/)).toBeInTheDocument()
    await closed()
    expect(state.version).toBe(3)
    expect(moldy.capture).not.toHaveBeenCalled()
    expect(state.log).toEqual(['appearance'])
    expect(screen.queryByRole('button', { name: REGENERATE })).not.toBeInTheDocument()
  })

  it('does not report a kept generated image as an error', async () => {
    const user = userEvent.setup()
    const { state } = renderPanel()
    state.uploadError = { status: 409, code: 'GENERATED_IMAGE_KEPT' }
    await saveApricot(user)
    expect(await screen.findByText('기존 이미지는 그대로 두었어요.')).toBeInTheDocument()
    expect(state.log).toEqual(['appearance', 'image'])
    expect(screen.queryByText(SYNC_PENDING)).not.toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    await closed()
  })

  it('keeps the draft and reports a conflict when another tab saved the look first', async () => {
    const user = userEvent.setup()
    const { state } = renderPanel()
    const dialog = await dressUpInApricot(user)
    state.version = 5
    await user.click(dialog.getByRole('button', { name: '저장' }))
    expect(await dialog.findByRole('alert')).toHaveTextContent('먼저 저장한 모습이 있어요')
    expect(moldy.capture).not.toHaveBeenCalled()
    expect(toast.success).not.toHaveBeenCalled()
    expect(dialog.getByRole('radio', { name: '살구' })).toBeChecked()

    await user.click(dialog.getByRole('button', { name: '저장' }))
    await closed()
    expect(state.version).toBe(6)
    expect(state.appearance).toEqual(expect.objectContaining({ tint: '#ffaf85' }))
  })

  it('photographs the saved look after a running entry capture of the older one', async () => {
    const shots: ((images: Blob[]) => void)[] = []
    moldy.capture.mockImplementation(() => new Promise<Blob[]>((resolve) => shots.push(resolve)))
    const user = userEvent.setup()
    const { state } = renderPanel({ version: 4, imageVersion: 3 })
    await waitFor(() => expect(shots).toHaveLength(1))
    await saveApricot(user)
    await waitFor(() => expect(state.version).toBe(5))
    await settle()
    expect(shots).toHaveLength(1)

    await act(async () => shots[0]([png()]))
    await waitFor(() => expect(shots).toHaveLength(2))
    expect(moldy.capture).toHaveBeenLastCalledWith([
      { id: AVATAR_AGENT_ID, appearance: expect.objectContaining({ tint: '#ffaf85' }) },
    ])
    await act(async () => shots[1]([png()]))
    await waitFor(() => expect(state.imageVersion).toBe(5))
    await closed()
    expect(screen.queryByText(SYNC_PENDING)).not.toBeInTheDocument()
  })

  it('stores the basic look as no look of its own', async () => {
    const user = userEvent.setup()
    const { state } = renderPanel({ appearance: { tint: '#ffaf85', head: 'beret' } })
    await user.click(await screen.findByRole('button', { name: '베레모 바꾸기' }))
    const dialog = within(await screen.findByRole('dialog', { name: '몰디 꾸미기' }))
    expect(dialog.getByRole('tab', { name: '모자, 베레모' })).toHaveAttribute(
      'aria-selected',
      'true',
    )
    await user.click(dialog.getByRole('button', { name: '기본 모습' }))
    await user.click(dialog.getByRole('button', { name: '저장' }))
    await closed()
    expect(state.version).toBe(3)
    expect(state.appearance).toBeNull()
  })

  it('shows the look without a way to change it when editing is not allowed', async () => {
    renderPanel({ appearance: { tint: '#ffaf85', head: 'beret' }, canEdit: false })
    const worn = await screen.findByRole('list', { name: '입고 있는 소품' })
    expect(within(worn).getByText('베레모')).toBeInTheDocument()
    expect(within(worn).queryByRole('button')).not.toBeInTheDocument()
    for (const name of ['꾸미기', '몰디 꾸미기'])
      expect(screen.getByRole('button', { name })).toBeDisabled()
  })
})

describe('AgentAppearancePanel entry recapture', () => {
  it.each<[string, AvatarServerOptions, number, number]>([
    ['3d image for an older look', { version: 4, imageVersion: 3 }, 1, 1],
    ['3d image from an older capture spec', { imageCaptureVersion: 1 }, 2, 1],
    ['no image', { hasImage: false, imageSource: null, imageVersion: null }, 1, 1],
    ['3d image already in sync', {}, 1, 0],
    ['3d image already at the newer spec', { imageCaptureVersion: 2 }, 2, 0],
    ['generated image', { imageSource: 'generated' }, 1, 0],
    ['image of unknown origin', { imageSource: null, imageVersion: null }, 1, 0],
    ['no edit permission', { hasImage: false, imageSource: null, canEdit: false }, 1, 0],
    ['no edit permission on an older look', { version: 4, imageVersion: 3, canEdit: false }, 1, 0],
  ])('%s', async (_, options, captureVersion, uploads) => {
    moldy.version = captureVersion
    const { state } = renderPanel(options)
    await screen.findByRole('button', { name: '꾸미기' })
    await settle()
    await waitFor(() => expect(state.uploads).toHaveLength(uploads))
    await settle()
    expect(state.uploads).toHaveLength(uploads)
    expect(moldy.capture).toHaveBeenCalledTimes(uploads)
    if (uploads) {
      expect(state.uploads[0].get('appearance_version')).toBe(String(state.version))
      expect(state.uploads[0].get('capture_version')).toBe(String(captureVersion))
    }
    if (options.canEdit === false) expect(screen.queryByText(SYNC_PENDING)).not.toBeInTheDocument()
  })

  it('says the entry capture stopped without claiming the look was just saved', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    moldy.capture.mockImplementation(timesOut)
    const { state } = renderPanel({ hasImage: false, imageSource: null })
    await waitFor(() => expect(moldy.capture).toHaveBeenCalledTimes(1))
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    expect(await screen.findByText(STOPPED_WITHOUT_IMAGE)).toBeInTheDocument()
    expect(screen.getByText(SYNC_PENDING)).toBeInTheDocument()
    expect(screen.queryByText(LOOK_ONLY)).not.toBeInTheDocument()
    expect(screen.queryByText(/기존 이미지는 그대로/)).not.toBeInTheDocument()
    expect(state.log).toEqual([])
  })

  it('says the current image stays when the entry capture for an older look stops', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    moldy.capture.mockImplementation(timesOut)
    const { state } = renderPanel({ version: 4, imageVersion: 3 })
    await waitFor(() => expect(moldy.capture).toHaveBeenCalledTimes(1))
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    expect(await screen.findByText(STOPPED)).toBeInTheDocument()
    expect(screen.getByText(SYNC_PENDING)).toBeInTheDocument()
    expect(state.log).toEqual([])
  })

  it('captures the ID default look when nothing was saved', async () => {
    const { state } = renderPanel({ hasImage: false, imageSource: null, appearance: null })
    await waitFor(() => expect(state.uploads).toHaveLength(1))
    expect(moldy.capture).toHaveBeenCalledWith([
      { id: AVATAR_AGENT_ID, appearance: defaultAppearance(AVATAR_AGENT_ID) },
    ])
  })

  it('skips entry capture without WebGL', async () => {
    gl.available = false
    const { state } = renderPanel({ hasImage: false, imageSource: null })
    await screen.findByRole('button', { name: '꾸미기' })
    await settle()
    expect(moldy.capture).not.toHaveBeenCalled()
    expect(state.log).toEqual([])
  })

  it('stops automatic recapture after two timeouts in a row and keeps the button', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    moldy.capture.mockImplementation(timesOut)
    const options: AvatarServerOptions = { hasImage: false, imageSource: null }
    for (let attempt = 0; attempt < 2; attempt++) {
      const { view } = renderPanel(options)
      await waitFor(() => expect(moldy.capture).toHaveBeenCalledTimes(attempt + 1))
      await act(() => vi.advanceTimersByTimeAsync(10_000))
      expect(await screen.findByText(SYNC_PENDING)).toBeInTheDocument()
      view.unmount()
    }

    moldy.capture.mockImplementation(async () => [png()])
    const { state } = renderPanel(options)
    const button = await screen.findByRole('button', { name: REGENERATE })
    expect(screen.getByText(/두 번 연속 시간을 넘겨/)).toBeInTheDocument()
    await settle()
    expect(moldy.capture).toHaveBeenCalledTimes(2)
    expect(state.uploads).toHaveLength(0)

    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    await user.click(button)
    await waitFor(() => expect(state.uploads).toHaveLength(1))
    expect(moldy.capture).toHaveBeenCalledTimes(3)
  })

  it('resumes automatic recapture on the next visit after the button succeeds', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    window.localStorage.setItem(TIMEOUTS_KEY, '2')
    const options: AvatarServerOptions = { hasImage: false, imageSource: null }
    const first = renderPanel(options)
    const button = await screen.findByRole('button', { name: REGENERATE })
    expect(screen.getByText(/두 번 연속 시간을 넘겨/)).toBeInTheDocument()
    await settle()
    expect(moldy.capture).not.toHaveBeenCalled()

    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    await user.click(button)
    await waitFor(() => expect(first.state.uploads).toHaveLength(1))
    expect(window.localStorage.getItem(TIMEOUTS_KEY)).toBeNull()
    await waitFor(() =>
      expect(screen.queryByText(/두 번 연속 시간을 넘겨/)).not.toBeInTheDocument(),
    )
    first.view.unmount()

    const second = renderPanel(options)
    await waitFor(() => expect(second.state.uploads).toHaveLength(1))
    expect(moldy.capture).toHaveBeenCalledTimes(2)
    expect(screen.queryByText(/두 번 연속 시간을 넘겨/)).not.toBeInTheDocument()
  })

  it('keeps the timeout count when the entry capture never starts', async () => {
    window.localStorage.setItem(TIMEOUTS_KEY, '1')
    const { state } = renderPanel({ hasImage: false, imageSource: null, withImageEtag: false })
    await screen.findByRole('button', { name: '꾸미기' })
    await settle()
    await waitFor(() => expect(screen.getByText(SYNC_PENDING)).toBeInTheDocument())
    expect(moldy.capture).not.toHaveBeenCalled()
    expect(state.log).toEqual([])
    expect(window.localStorage.getItem(TIMEOUTS_KEY)).toBe('1')
  })

  it('resets the timeout count after an entry capture succeeds', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    moldy.capture.mockImplementation(timesOut)
    const options: AvatarServerOptions = { hasImage: false, imageSource: null }
    const first = renderPanel(options)
    await waitFor(() => expect(moldy.capture).toHaveBeenCalledTimes(1))
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    await screen.findByText(SYNC_PENDING)
    first.view.unmount()

    moldy.capture.mockImplementation(async () => [png()])
    const second = renderPanel(options)
    await waitFor(() => expect(second.state.uploads).toHaveLength(1))
    second.view.unmount()

    moldy.capture.mockImplementation(timesOut)
    const third = renderPanel(options)
    await waitFor(() => expect(moldy.capture).toHaveBeenCalledTimes(3))
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    await screen.findByText(SYNC_PENDING)
    third.view.unmount()

    renderPanel(options)
    await waitFor(() => expect(moldy.capture).toHaveBeenCalledTimes(4))
  })

  it('resets the timeout count after an entry capture fails for another reason', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const options: AvatarServerOptions = { hasImage: false, imageSource: null }
    moldy.capture.mockImplementation(timesOut)
    const first = renderPanel(options)
    await waitFor(() => expect(moldy.capture).toHaveBeenCalledTimes(1))
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    await screen.findByText(STOPPED_WITHOUT_IMAGE)
    first.view.unmount()

    moldy.capture.mockImplementation(() => Promise.reject(captureError('context-lost')))
    const second = renderPanel(options)
    await waitFor(() => expect(moldy.capture).toHaveBeenCalledTimes(2))
    await screen.findByText(SYNC_PENDING)
    expect(second.state.uploads).toHaveLength(0)
    second.view.unmount()

    moldy.capture.mockImplementation(timesOut)
    const third = renderPanel(options)
    await waitFor(() => expect(moldy.capture).toHaveBeenCalledTimes(3))
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    await screen.findByText(STOPPED_WITHOUT_IMAGE)
    third.view.unmount()

    moldy.capture.mockImplementation(async () => [png()])
    const fourth = renderPanel(options)
    await waitFor(() => expect(fourth.state.uploads).toHaveLength(1))
    expect(screen.queryByText(/두 번 연속 시간을 넘겨/)).not.toBeInTheDocument()
  })
})

describe('AgentAppearancePanel generated image', () => {
  it('keeps a generated image when the look is saved', async () => {
    const user = userEvent.setup()
    const { state } = renderPanel({ imageSource: 'generated', imageVersion: null })
    expect(await screen.findByText(PROTECTED)).toBeInTheDocument()
    await saveApricot(user)
    await closed()
    expect(state.version).toBe(3)
    expect(moldy.capture).not.toHaveBeenCalled()
    expect(state.imageSource).toBe('generated')
  })

  it('keeps an image of unknown origin when the look is saved and offers the switch', async () => {
    const user = userEvent.setup()
    const { state } = renderPanel({ imageSource: null, imageVersion: null })
    expect(await screen.findByText(PROTECTED)).toBeInTheDocument()
    expect(await screen.findByRole('button', { name: '3D 외형으로 바꾸기' })).toBeInTheDocument()
    await saveApricot(user)
    await closed()
    expect(state.version).toBe(3)
    expect(moldy.capture).not.toHaveBeenCalled()
    expect(state.uploads).toHaveLength(0)
    expect(state.log).toEqual(['appearance'])
    expect(screen.getByRole('button', { name: '3D 외형으로 바꾸기' })).toBeInTheDocument()
  })

  it('switches to the 3D look with the confirmed image ETag', async () => {
    const user = userEvent.setup()
    const { state } = renderPanel({ imageSource: 'generated', imageVersion: null })
    await user.click(await screen.findByRole('button', { name: '3D 외형으로 바꾸기' }))
    const dialog = await screen.findByRole('alertdialog')
    const etag = etagOf(state.updatedAt)
    await user.click(within(dialog).getByRole('button', { name: '바꾸기' }))
    await waitFor(() => expect(state.uploads).toHaveLength(1))
    expect(state.uploads[0].get('replace_generated')).toBe('true')
    expect(state.uploadHeaders[0]).toBe(etag)
    expect(state.imageSource).toBe('3d')
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: '3D 외형으로 바꾸기' })).not.toBeInTheDocument(),
    )
  })

  it('asks again with the new image when another tab changed it after confirming', async () => {
    const user = userEvent.setup()
    const { state, bump } = renderPanel({ imageSource: 'generated', imageVersion: null })
    await user.click(await screen.findByRole('button', { name: '3D 외형으로 바꾸기' }))
    const dialog = await screen.findByRole('alertdialog')
    const seen = etagOf(state.updatedAt)
    bump()
    await user.click(within(dialog).getByRole('button', { name: '바꾸기' }))

    expect(
      await screen.findByText(/확인하는 사이 다른 곳에서 이미지가 바뀌었어요/),
    ).toBeInTheDocument()
    expect(state.conflicts).toBe(1)
    expect(state.uploadHeaders[0]).toBe(seen)
    expect(state.imageSource).toBe('generated')
    await waitFor(() =>
      expect(screen.getByRole('img', { name: '몰디', hidden: true }).getAttribute('src')).toContain(
        `v=${state.clock}`,
      ),
    )
    const again = await screen.findByRole('alertdialog')
    await waitFor(() => expect(within(again).getByRole('button', { name: '바꾸기' })).toBeEnabled())
    const fresh = etagOf(state.updatedAt)
    await user.click(within(again).getByRole('button', { name: '바꾸기' }))
    await waitFor(() => expect(state.uploads).toHaveLength(1))
    expect(state.uploadHeaders[1]).toBe(fresh)
    expect(state.imageSource).toBe('3d')
  })
})
