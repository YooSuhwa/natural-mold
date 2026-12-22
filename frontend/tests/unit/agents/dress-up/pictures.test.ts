import type { Appearance } from '@moldy/moldy-character/appearance'
import type * as Pictures from '@/lib/agents/dress-up/pictures'

interface FakeRig {
  lost: boolean
  shoot: ReturnType<typeof vi.fn>
  portrait: ReturnType<typeof vi.fn>
  dispose: ReturnType<typeof vi.fn>
}

const world = vi.hoisted(() => ({
  webgl: true,
  rigs: [] as FakeRig[],
  onOpen: (() => {}) as (rig: FakeRig) => void,
}))

vi.mock('@/lib/agents/avatar-capture', () => ({ supportsWebGL: () => world.webgl }))
vi.mock('@moldy/moldy-character/dress-up', () => ({
  createThumbnailRig: () => {
    const rig: FakeRig = {
      lost: false,
      shoot: vi.fn(async () => new Blob(['item'])),
      portrait: vi.fn(async () => new Blob(['portrait'])),
      dispose: vi.fn(),
    }
    world.rigs.push(rig)
    world.onOpen(rig)
    return rig
  },
}))

const BLUE = '#7cbcf0'
const LOOK: Appearance = {
  tint: BLUE,
  shape: 'normal',
  top: 'none',
  head: 'none',
  face: 'none',
  neck: 'none',
  hand: 'none',
}

let pictures: typeof Pictures

const soon = () => vi.advanceTimersByTimeAsync(100)

function want(job: Pictures.PictureJob) {
  const listener = vi.fn()
  const stop = pictures.watchPicture(job.key, listener)
  pictures.requestPicture(job)
  return { listener, stop }
}

beforeEach(async () => {
  vi.useFakeTimers()
  vi.resetModules()
  world.webgl = true
  world.rigs = []
  world.onOpen = () => {}
  let made = 0
  URL.createObjectURL = vi.fn(() => `blob:picture-${++made}`)
  URL.revokeObjectURL = vi.fn()
  pictures = await import('@/lib/agents/dress-up/pictures')
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('item pictures', () => {
  it('shoots a picture once, tells its watchers, and reuses it afterwards', async () => {
    const job = pictures.partPicture('head', 'beret', BLUE)
    const first = want(job)
    expect(pictures.pictureUrl(job.key)).toBeUndefined()
    await soon()
    expect(first.listener).toHaveBeenCalledTimes(1)
    expect(pictures.pictureUrl(job.key)).toBe('blob:picture-1')
    want(pictures.partPicture('head', 'beret', BLUE.toUpperCase()))
    await soon()
    expect(world.rigs).toHaveLength(1)
    expect(world.rigs[0].shoot).toHaveBeenCalledTimes(1)
    expect(world.rigs[0].shoot).toHaveBeenCalledWith({
      part: 'head',
      id: 'beret',
      tint: BLUE,
      alone: false,
    })
  })

  it('keeps the old picture on screen until the one in the new color is ready', async () => {
    const job = pictures.partPicture('head', 'beret', BLUE)
    want(job)
    await soon()
    pictures.requestPicture(pictures.partPicture('head', 'beret', '#ffaf85'))
    expect(pictures.pictureUrl(job.key)).toBe('blob:picture-1')
    await soon()
    expect(pictures.pictureUrl(job.key)).toBe('blob:picture-2')
    expect(URL.revokeObjectURL).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(2_000)
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:picture-1')
  })

  it('shoots an item shown without a body only once for every body color', async () => {
    want(pictures.partPicture('hand', 'mug', BLUE))
    want(pictures.partPicture('head', 'beret', BLUE, true))
    await soon()
    want(pictures.partPicture('hand', 'mug', '#ffaf85'))
    want(pictures.partPicture('head', 'beret', '#ffaf85', true))
    await soon()
    expect(world.rigs[0].shoot).toHaveBeenCalledTimes(2)
  })

  it('does not shoot what has left the screen before its turn', async () => {
    const left = pictures.partPicture('head', 'beret', BLUE)
    const stayed = pictures.partPicture('head', 'crown', BLUE)
    want(left).stop()
    want(stayed)
    await soon()
    expect(world.rigs[0].shoot.mock.calls.map(([shot]) => shot.id)).toEqual(['crown'])
    expect(pictures.pictureUrl(left.key)).toBeUndefined()
  })

  it('leaves the rest of the frame to the page after a slow picture', async () => {
    let clock = 0
    vi.spyOn(performance, 'now').mockImplementation(() => clock)
    world.onOpen = (rig) =>
      rig.shoot.mockImplementation(async () => {
        clock += 40
        return new Blob(['item'])
      })
    for (const id of ['beret', 'crown', 'ribbon']) want(pictures.partPicture('head', id, BLUE))
    await vi.advanceTimersByTimeAsync(17)
    expect(world.rigs[0].shoot).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(39)
    expect(world.rigs[0].shoot).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(200)
    expect(world.rigs[0].shoot).toHaveBeenCalledTimes(3)
  })

  it('goes on to the next picture when one cannot be made', async () => {
    world.onOpen = (rig) =>
      rig.shoot.mockRejectedValueOnce(new Error('broken item')).mockResolvedValue(new Blob(['ok']))
    const broken = pictures.partPicture('head', 'beret', BLUE)
    const fine = pictures.partPicture('head', 'crown', BLUE)
    want(broken)
    want(fine)
    await soon()
    expect(pictures.pictureUrl(broken.key)).toBeNull()
    expect(pictures.pictureUrl(fine.key)).toBe('blob:picture-1')
  })
})

describe('the hidden stage behind the pictures', () => {
  it('closes after half a minute without work and opens again when needed', async () => {
    want(pictures.partPicture('head', 'beret', BLUE))
    await soon()
    await vi.advanceTimersByTimeAsync(pictures.RIG_KEEP_MS - 1_000)
    expect(world.rigs[0].dispose).not.toHaveBeenCalled()
    want(pictures.partPicture('head', 'crown', BLUE))
    await soon()
    await vi.advanceTimersByTimeAsync(pictures.RIG_KEEP_MS - 1_000)
    expect(world.rigs[0].dispose).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1_000)
    expect(world.rigs[0].dispose).toHaveBeenCalledTimes(1)
    const later = pictures.partPicture('head', 'ribbon', BLUE)
    want(later)
    await soon()
    expect(world.rigs).toHaveLength(2)
    expect(pictures.pictureUrl(later.key)).toBe('blob:picture-3')
  })

  it('shoots the same picture again after the graphics context is lost', async () => {
    world.onOpen = (rig) => {
      if (world.rigs.length > 1) return
      rig.shoot.mockImplementation(async () => {
        rig.lost = true
        return null
      })
    }
    const job = pictures.partPicture('head', 'beret', BLUE)
    want(job)
    await soon()
    expect(world.rigs).toHaveLength(2)
    expect(world.rigs[0].dispose).toHaveBeenCalledTimes(1)
    expect(pictures.pictureUrl(job.key)).toBe('blob:picture-1')
  })

  it('gives up on pictures when the graphics context keeps getting lost', async () => {
    world.onOpen = (rig) =>
      rig.shoot.mockImplementation(async () => {
        rig.lost = true
        return null
      })
    const job = pictures.partPicture('head', 'beret', BLUE)
    const { listener } = want(job)
    await soon()
    expect(world.rigs).toHaveLength(3)
    expect(world.rigs.every((rig) => rig.dispose.mock.calls.length === 1)).toBe(true)
    expect(listener).toHaveBeenCalled()
    expect(pictures.pictureUrl(job.key)).toBeNull()
    want(pictures.partPicture('head', 'crown', BLUE))
    await soon()
    expect(world.rigs).toHaveLength(3)
  })

  it('never opens without WebGL and says that no picture is coming', async () => {
    world.webgl = false
    const job = pictures.partPicture('head', 'beret', BLUE)
    const { listener } = want(job)
    await soon()
    expect(world.rigs).toHaveLength(0)
    expect(listener).toHaveBeenCalledTimes(1)
    expect(pictures.pictureUrl(job.key)).toBeNull()
  })
})

describe('portraits', () => {
  const portrait = (index: number) =>
    pictures.portraitPicture({ ...LOOK, tint: `#0000${index.toString(16).padStart(2, '0')}` })

  it('keeps the latest ones and the one on screen, and frees the rest', async () => {
    const shown = portrait(0)
    want(shown)
    await soon()
    for (let index = 1; index <= 30; index++) {
      const { stop } = want(portrait(index))
      await soon()
      stop()
    }
    expect(pictures.pictureUrl(shown.key)).toBe('blob:picture-1')
    expect(pictures.pictureUrl(portrait(1).key)).toBeUndefined()
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:picture-2')
    expect(URL.revokeObjectURL).not.toHaveBeenCalledWith('blob:picture-1')
    const kept = Array.from({ length: 31 }, (_, index) => pictures.pictureUrl(portrait(index).key))
    expect(kept.filter(Boolean)).toHaveLength(25)
  })

  it('treats the same look as the same portrait however its color is written', () => {
    expect(pictures.portraitPicture({ ...LOOK, tint: BLUE.toUpperCase() }).key).toBe(
      pictures.portraitPicture(LOOK).key,
    )
    expect(pictures.portraitPicture({ ...LOOK, head: 'beret' }).key).not.toBe(
      pictures.portraitPicture(LOOK).key,
    )
  })
})
