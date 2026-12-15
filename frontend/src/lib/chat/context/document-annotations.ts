import { z } from 'zod'
import type { ResourceContextReference } from './resource-context'

export const MAX_DOCUMENT_ANNOTATIONS = 8
const position = z.number().int().min(0).max(2147483647)
const item = z
  .object({
    number: z.number().int().min(1).max(MAX_DOCUMENT_ANNOTATIONS),
    quote: z.string().trim().min(1).max(2000),
    comment: z.string().max(2000).optional(),
    start: position,
    end: position,
    page: z.number().int().min(1).max(10000).optional(),
    sheet: z.string().min(1).max(255).optional(),
    cells: z
      .string()
      .regex(/^[A-Z]{1,3}[1-9][0-9]{0,6}(:[A-Z]{1,3}[1-9][0-9]{0,6})?$/)
      .optional(),
  })
  .strict()
  .refine(
    (n) =>
      Boolean(n.sheet) === Boolean(n.cells) &&
      !(n.sheet && n.page) &&
      (n.end > n.start || n.cells?.includes(':')),
  )

export const documentAnnotationsSchema = z
  .object({
    version_number: position.positive(),
    items: z.array(item).min(1).max(MAX_DOCUMENT_ANNOTATIONS),
  })
  .strict()
  .refine(({ items }) => new Set(items.map(locationKey)).size === items.length)
  .refine((value) => new TextEncoder().encode(JSON.stringify(value)).length <= 32768)

type DocumentReference = Extract<ResourceContextReference, { kind: 'artifact' }>
export type DocumentSelection = Omit<z.infer<typeof item>, 'number'>
export type DocumentNote = {
  readonly reference: DocumentReference
  readonly sourceId: string
  readonly versionNumber: number
  readonly selection: DocumentSelection
}

function locationKey({ sheet, cells, page, start, end }: DocumentSelection) {
  return JSON.stringify([page, sheet, cells, start, end])
}

export function noteKey(note: DocumentNote) {
  return JSON.stringify([note.reference.id, note.reference.version_id, locationKey(note.selection)])
}

export function withDocumentNotes(
  refs: readonly ResourceContextReference[],
  notes: readonly DocumentNote[],
): readonly ResourceContextReference[] {
  if (!notes.length) return refs
  const result = [...refs]
  for (const [i, note] of notes.entries()) {
    const { reference, versionNumber, selection } = note
    const index = result.findIndex(
      (r) =>
        r.kind === 'artifact' && r.id === reference.id && r.version_id === reference.version_id,
    )
    const existing = result[index]
    const ref = existing?.kind === 'artifact' ? existing : reference
    const items = [...(ref.annotations?.items ?? []), { ...selection, number: i + 1 }]
    const next = { ...ref, annotations: { version_number: versionNumber, items } }
    if (index === -1) result.push(next)
    else result[index] = next
  }
  return result
}
