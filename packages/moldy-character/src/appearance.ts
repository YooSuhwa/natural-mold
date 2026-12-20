import { z } from 'zod'
import { APPEARANCE_OPTIONS, CATALOG_ITEMS, EMPLOYEE_TINTS, TINT_PRESETS } from './catalog.generated'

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

export function selectableOptions<K extends keyof Choices>(slot: K, current?: Choices[K][number]) {
  const values: readonly Choices[K][number][] = appearanceOptions[slot]
  return values.filter((id) => id === current || !hiddenItems.has(slot + '/' + id))
}

function pick<T>(values: readonly T[]): T {
  return values[Math.floor(Math.random() * values.length)]
}

export function randomAppearance(): Appearance {
  return {
    tint: pick(tints), shape: pick(selectableOptions('shape')), top: pick(selectableOptions('top')),
    head: pick(selectableOptions('head')), face: pick(selectableOptions('face')),
    neck: pick(selectableOptions('neck')), hand: pick(selectableOptions('hand')),
  }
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
