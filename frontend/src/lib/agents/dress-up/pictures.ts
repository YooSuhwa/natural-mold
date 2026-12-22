import type { Appearance } from '@moldy/moldy-character/appearance'
import type { ThumbnailRig } from '@moldy/moldy-character/dress-up'
import { supportsWebGL } from '@/lib/agents/avatar-capture'
import type { DressUpPart } from './outfit'

export interface PictureJob {
  key: string
  version: string
  shoot: (rig: ThumbnailRig) => Promise<Blob | null>
}

const ITEM_TINT = '#7cbcf0'
const PORTRAIT = 'portrait/'

export function partPicture(
  part: DressUpPart | 'tint',
  id: string,
  tint: string,
  itemOnly = part === 'hand',
): PictureJob {
  const alone = itemOnly && id !== 'none'
  const version = part === 'tint' ? id : alone ? ITEM_TINT : tint.toLowerCase()
  return {
    key: [itemOnly ? 'item' : 'worn', part, id].join('/'),
    version,
    shoot: (rig) => rig.shoot({ part, id, tint: version, alone: itemOnly }),
  }
}

export function portraitPicture(look: Appearance): PictureJob {
  const { tint, shape, top, head, face, neck, hand } = look
  return {
    key: PORTRAIT + [tint.toLowerCase(), shape, top, head, face, neck, hand].join('/'),
    version: '',
    shoot: (rig) => rig.portrait(look),
  }
}

export const RIG_KEEP_MS = 30_000
const FRAME_SHARE_MS = 6
const REVOKE_DELAY_MS = 2_000
const PORTRAITS_KEPT = 24
const LOSSES_ALLOWED = 2

interface Picture {
  url: string | null
  version: string
}

const pictures = new Map<string, Picture>()
const waiting = new Map<string, PictureJob>()
const watchers = new Map<string, Set<() => void>>()
let rig: ThumbnailRig | null = null
let keepRig: ReturnType<typeof setTimeout> | undefined
let working = false
let unavailable = false
let losses = 0

function closeRig() {
  clearTimeout(keepRig)
  rig?.dispose()
  rig = null
}

function giveUp() {
  unavailable = true
  waiting.clear()
  closeRig()
  for (const listeners of watchers.values()) listeners.forEach((listener) => listener())
}

async function openRig(): Promise<ThumbnailRig> {
  if (!supportsWebGL()) throw new Error('WebGL is unavailable')
  const { createThumbnailRig } = await import('@moldy/moldy-character/dress-up')
  return createThumbnailRig()
}

function dropOldPortraits() {
  const portraits = [...pictures.keys()].filter((key) => key.startsWith(PORTRAIT))
  for (const key of portraits.slice(0, Math.max(0, portraits.length - PORTRAITS_KEPT))) {
    if (watchers.has(key)) continue
    const url = pictures.get(key)?.url
    if (url) URL.revokeObjectURL(url)
    pictures.delete(key)
  }
}

function keep({ key, version }: PictureJob, image: Blob | null) {
  if (unavailable) return
  if (image) losses = 0
  const old = pictures.get(key)?.url
  pictures.set(key, { url: image && URL.createObjectURL(image), version })
  watchers.get(key)?.forEach((listener) => listener())
  if (old) setTimeout(() => URL.revokeObjectURL(old), REVOKE_DELAY_MS)
  dropOldPortraits()
}

async function develop(job: PictureJob, open: ThumbnailRig) {
  try {
    return await job.shoot(open)
  } catch {
    return null
  }
}

function shootWaiting(open: ThumbnailRig) {
  const started = performance.now()
  for (const [key, job] of waiting) {
    waiting.delete(key)
    const image = develop(job, open)
    if (open.lost) {
      waiting.set(key, job)
      if (++losses > LOSSES_ALLOWED) giveUp()
      else closeRig()
      break
    }
    void image.then((blob) => keep(job, blob))
    if (performance.now() - started > FRAME_SHARE_MS) break
  }
  return performance.now() - started
}

const nextFrame = () => new Promise((resolve) => requestAnimationFrame(resolve))
const rest = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))

async function work() {
  if (working) return
  working = true
  clearTimeout(keepRig)
  try {
    while (waiting.size) {
      await nextFrame()
      rig ??= await openRig()
      await rest(shootWaiting(rig))
    }
    keepRig = setTimeout(closeRig, RIG_KEEP_MS)
  } catch {
    giveUp()
  } finally {
    working = false
  }
}

export function requestPicture(job: PictureJob) {
  if (unavailable || pictures.get(job.key)?.version === job.version) return
  waiting.set(job.key, job)
  void work()
}

export function watchPicture(key: string, listener: () => void) {
  const listeners = watchers.get(key) ?? new Set()
  watchers.set(key, listeners.add(listener))
  return () => {
    listeners.delete(listener)
    if (listeners.size) return
    watchers.delete(key)
    waiting.delete(key)
  }
}

export function pictureUrl(key: string): string | null | undefined {
  return pictures.has(key) ? pictures.get(key)?.url : unavailable ? null : undefined
}
