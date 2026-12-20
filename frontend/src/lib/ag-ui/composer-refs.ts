import { z } from 'zod'

const key = z.string().regex(/^[a-zA-Z][a-zA-Z0-9_-]{0,39}$/)
const target = z
  .object({
    key,
    kind: z.enum(['agent', 'skill', 'tool', 'mcp_tool', 'room']),
    id: z.string().uuid(),
    revision: z.string().min(1).max(128),
  })
  .strict()
const feature = z
  .object({
    key,
    kind: z.literal('feature'),
    id: z.enum(['agent.draft', 'task.start']),
    revision: z.literal('1'),
  })
  .strict()
const display = z.string().min(1).max(256)
export const composerRefsSchema = z
  .object({
    version: z.literal(1),
    bindings: z.array(z.union([target, feature])).max(8),
    segments: z
      .array(
        z.union([
          z.object({ ref: key, display }).strict(),
          z.object({ text: z.string().min(1) }).strict(),
          z.object({ resourceIndex: z.number().int().min(0).max(7), display }).strict(),
        ]),
      )
      .min(1)
      .max(256),
  })
  .strict()
  .refine(({ bindings, segments }) => {
    const keys = new Set(bindings.map((b) => b.key))
    const identities = new Set(bindings.map((b) => JSON.stringify([b.kind, b.id, b.revision])))
    const used = new Set(segments.flatMap((s) => ('ref' in s ? [s.ref] : [])))
    return (
      (keys.size > 0 || segments.some((s) => 'resourceIndex' in s)) &&
      keys.size === bindings.length &&
      identities.size === keys.size &&
      used.size === keys.size &&
      Array.from(used).every((ref) => keys.has(ref))
    )
  })
export type ComposerRefs = z.infer<typeof composerRefsSchema>
export const catalogEntry = target
  .omit({ key: true })
  .extend({
    kind: z.enum(['agent', 'skill', 'tool', 'mcp_tool', 'room', 'conversation']),
    label: z.string().trim().min(1).max(255),
    subtitle: z.string().nullish(),
    availability: z.literal('available'),
    allowed_intents: z.array(z.string()).refine((allowed) => allowed.includes('view')),
  })
  .strip()
type CatalogTarget = Omit<z.infer<typeof target>, 'key'>
type PlatformAction = Omit<z.infer<typeof feature>, 'key'>
export type InlineTarget = (CatalogTarget | PlatformAction) & {
  label: string
  subtitle?: string | null
}
export type Placement = { start: number; display: string; target: InlineTarget }
export type DraftChoices = { text: string; places: Placement[] }
export function relocate(previous: DraftChoices, text: string): Placement[] {
  const before = previous.text
  if (text === before) return previous.places
  let prefix = 0
  while (prefix < before.length && before[prefix] === text[prefix]) prefix++
  let suffix = 0
  while (
    suffix < Math.min(before.length, text.length) - prefix &&
    before[before.length - suffix - 1] === text[text.length - suffix - 1]
  )
    suffix++
  return previous.places.flatMap((place) => {
    if (place.start + place.display.length <= prefix) return [place]
    if (place.start >= before.length - suffix)
      return [{ ...place, start: place.start + text.length - before.length }]
    return []
  })
}
export function compose(text: string, places: Placement[]): ComposerRefs | undefined {
  if (!places.length) return
  const bindings: ComposerRefs['bindings'] = []
  const segments: ComposerRefs['segments'] = []
  let offset = 0
  for (const { start, display, target } of [...places].sort((a, b) => a.start - b.start)) {
    if (start < offset || text.slice(start, start + display.length) !== display)
      throw new Error('Selection no longer matches message')
    if (start > offset) segments.push({ text: text.slice(offset, start) })
    const { kind, id, revision } = target
    const found = bindings.find((b) => b.id === id && b.kind === kind && b.revision === revision)
    const key = found?.key ?? 'r' + bindings.length
    if (!found) {
      if (kind === 'feature') bindings.push({ key, id, kind, revision })
      else bindings.push({ key, id, kind, revision })
    }
    segments.push({ ref: key, display })
    offset = start + display.length
  }
  if (offset < text.length) segments.push({ text: text.slice(offset) })
  return composerRefsSchema.parse({ version: 1, bindings, segments })
}
