import { z } from 'zod'
import { APPEARANCE_OPTIONS, CATALOG_ITEMS, EMPLOYEE_TINTS, INCOMPATIBLE, TINT_PRESETS } from './catalog.generated'

export const appearanceOptions = APPEARANCE_OPTIONS

export const tints = TINT_PRESETS
export const expressions = [
  'neutral', 'focus', 'think', 'happy', 'surprised', 'nervous', 'sad', 'error', 'sleep', 'loading', 'wink',
] as const
export type Expression = (typeof expressions)[number]
export type Appearance = {
  [K in keyof typeof appearanceOptions]: (typeof appearanceOptions)[K][number]
} & { tint: string }

const employeeTints = EMPLOYEE_TINTS
export function defaultAppearance(agentId: string): Appearance {
  let hash = 2166136261
  for (const letter of agentId) hash = Math.imul(hash ^ letter.charCodeAt(0), 16777619)
  const seed = hash >>> 0
  return {
    tint: employeeTints[seed % employeeTints.length], shape: 'normal', top: 'sprout', head: 'none',
    face: 'none', neck: (seed >>> 8) % 3 === 0 ? 'bowtie' : 'none', hand: 'none',
  }
}

const hiddenItems = new Set<string>(
  CATALOG_ITEMS.filter((item) => item.hidden).map((item) => item.slot + '/' + item.id),
)

type Choices = typeof appearanceOptions
export const itemSlots = ['top', 'head', 'face', 'neck', 'hand'] as const
export type ItemSlot = (typeof itemSlots)[number]
type Outfit = Partial<Record<keyof Choices, string>>

export function sameAppearance(a: Appearance | null, b: Appearance | null) {
  if (!a || !b) return a === b
  return (
    a.tint.toLowerCase() === b.tint.toLowerCase() &&
    a.shape === b.shape &&
    itemSlots.every((slot) => a[slot] === b[slot])
  )
}

export function conflictingSlots(look: Outfit, slot: keyof Choices, id: string): ItemSlot[] {
  const blocked = INCOMPATIBLE[slot + '/' + id]
  if (!blocked) return []
  return itemSlots.filter((other) => other !== slot && blocked.includes(other + '/' + look[other]))
}

export function isCompatible(look: Outfit) {
  return itemSlots.every((slot) => !look[slot] || conflictingSlots(look, slot, look[slot]).length === 0)
}

export function selectableOptions<K extends keyof Choices>(slot: K, current?: Choices[K][number], look?: Outfit) {
  const values: readonly Choices[K][number][] = appearanceOptions[slot]
  return values.filter(
    (id) =>
      id === current ||
      (!hiddenItems.has(slot + '/' + id) && !(look && conflictingSlots(look, slot, id).length)),
  )
}

function pick<T>(values: readonly T[]): T {
  return values[Math.floor(Math.random() * values.length)]
}

export function randomAppearance(): Appearance {
  const tint = pick(tints)
  const shape = pick(selectableOptions('shape'))
  const look: Outfit = { top: 'none', head: 'none', face: 'none', neck: 'none', hand: 'none' }
  const top = (look.top = pick(selectableOptions('top', undefined, look)))
  const head = (look.head = pick(selectableOptions('head', undefined, look)))
  const face = (look.face = pick(selectableOptions('face', undefined, look)))
  const neck = (look.neck = pick(selectableOptions('neck', undefined, look)))
  const hand = pick(selectableOptions('hand', undefined, look))
  return { tint, shape, top, head, face, neck, hand }
}

export interface AppearanceRecord {
  agent_id: string
  version: number
  appearance: Appearance | null
  can_edit: boolean
  image_etag?: string
}

const uuid = z.guid()
const color = z.string().regex(/^#[0-9a-f]{6}$/i)
const appearanceRecord = z.object({
  agent_id: uuid, version: z.number().int().nonnegative(), can_edit: z.boolean(),
  appearance: z.record(z.string(), z.unknown()).nullable(),
  image_etag: z.string().min(1).optional(),
})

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
