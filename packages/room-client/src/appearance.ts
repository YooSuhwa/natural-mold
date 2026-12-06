import { z } from 'zod'
import { apiFetch } from './api-client'

export const appearanceOptions = {
  shape: ['normal', 'tall', 'chubby', 'mini'],
  top: ['sprout', 'flower', 'antenna', 'none'],
  head: ['none', 'mailcap', 'headphones', 'hardhat', 'beret', 'crown', 'ribbon', 'beanie', 'party', 'chef'],
  face: ['none', 'glasses', 'sunglasses', 'monocle', 'heart'],
  neck: ['none', 'bowtie', 'scarf', 'tie', 'bell'],
  hand: ['none', 'book', 'mug', 'wrench', 'magnifier', 'pencil', 'pea-pod-cushion', 'leaf-coaster'],
} as const

export const tints = [
  '#5fd6b4', '#4cc3c9', '#8fd36a', '#7cbcf0', '#b49ce0', '#ffaf85', '#f6a3c6', '#f0d264', '#9aa3ad',
] as const
export const expressions = [
  'neutral', 'focus', 'think', 'happy', 'surprised', 'nervous', 'sad', 'error', 'sleep', 'loading', 'wink',
] as const
export type Expression = (typeof expressions)[number]
export type Appearance = {
  [K in keyof typeof appearanceOptions]: (typeof appearanceOptions)[K][number]
} & { tint: string }

// Keep the original employee ID palette and neck accessory assignment across rooms and releases.
const employeeTints = ['#68c9a6', '#74b8ca', '#a9bd76', '#dba877', '#b098ce', '#efa8ad'] as const
export function defaultAppearance(agentId: string): Appearance {
  let hash = 2166136261
  for (const letter of agentId) hash = Math.imul(hash ^ letter.charCodeAt(0), 16777619)
  const seed = hash >>> 0
  return {
    tint: employeeTints[seed % employeeTints.length], shape: 'normal', top: 'sprout', head: 'none',
    face: 'none', neck: (seed >>> 8) % 3 === 0 ? 'bowtie' : 'none', hand: 'none',
  }
}

function pick<T>(values: readonly T[]): T {
  return values[Math.floor(Math.random() * values.length)]
}

export function randomAppearance(): Appearance {
  return {
    tint: pick(tints), shape: pick(appearanceOptions.shape), top: pick(appearanceOptions.top),
    head: pick(appearanceOptions.head), face: pick(appearanceOptions.face),
    neck: pick(appearanceOptions.neck), hand: pick(appearanceOptions.hand),
  }
}

export interface AppearanceRecord {
  agent_id: string
  version: number
  appearance: Appearance | null
  can_edit: boolean
}

const uuid = z.guid()
const color = z.string().regex(/^#[0-9a-f]{6}$/i)
const appearanceRecord = z.object({
  agent_id: uuid, version: z.number().int().nonnegative(), can_edit: z.boolean(),
  appearance: z.record(z.string(), z.unknown()).nullable(),
})

/** Older client versions can still display saved outfits that contain a retired or newer item. */
export function parseAppearanceRecord(value: unknown, agentId: string): AppearanceRecord {
  const record = appearanceRecord.parse(value)
  if (record.agent_id !== agentId) throw new Error('Appearance belongs to a different agent')
  if (!record.appearance) return { ...record, appearance: null }
  const defaults = defaultAppearance(agentId)
  const outfit = z.object({
    tint: color.toLowerCase().catch(defaults.tint),
    shape: z.enum(appearanceOptions.shape).catch(defaults.shape),
    top: z.enum(appearanceOptions.top).catch(defaults.top),
    head: z.enum(appearanceOptions.head).catch(defaults.head),
    face: z.enum(appearanceOptions.face).catch(defaults.face),
    neck: z.enum(appearanceOptions.neck).catch(defaults.neck),
    hand: z.enum(appearanceOptions.hand).catch(defaults.hand),
  }).parse(record.appearance)
  return { ...record, appearance: outfit }
}

function appearancePath(roomId: string, agentId: string) {
  return '/api/rooms/' + uuid.parse(roomId) + '/agents/' + uuid.parse(agentId) + '/appearance'
}

export async function readAppearance(roomId: string, agentId: string, signal?: AbortSignal) {
  const value = await apiFetch<unknown>(appearancePath(roomId, agentId), { signal, cache: 'no-store' })
  return parseAppearanceRecord(value, agentId)
}

export async function saveAppearance(
  roomId: string, agentId: string, expectedVersion: number, appearance: Appearance | null, signal?: AbortSignal,
) {
  const value = await apiFetch<unknown>(appearancePath(roomId, agentId), {
    method: 'PUT', signal, cache: 'no-store',
    body: JSON.stringify({ expected_version: expectedVersion, appearance }),
  })
  return parseAppearanceRecord(value, agentId)
}
