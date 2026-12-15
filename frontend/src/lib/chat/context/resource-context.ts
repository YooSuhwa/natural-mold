import { z } from 'zod'
import { documentAnnotationsSchema } from './document-annotations'

export const MAX_RESOURCE_CONTEXT_REFERENCES = 8

const baseReferenceShape = {
  id: z.string().uuid(),
  label: z.string().trim().min(1).max(255).optional(),
}

const documentSelection = z
  .object({
    run_id: z.string().uuid(),
    job_id: z.string().uuid(),
    revision: z.number().int().positive(),
    blocks: z.tuple([z.string().regex(/^[0-9a-f]{64}$/)]),
  })
  .strict()
  .optional()

export const resourceContextReferenceSchema = z.discriminatedUnion('kind', [
  z
    .object({
      kind: z.literal('file'),
      document_selection: documentSelection,
      ...baseReferenceShape,
    })
    .strict()
    .readonly(),
  z
    .object({
      kind: z.literal('artifact'),
      annotations: documentAnnotationsSchema.optional(),
      working_generation: z.number().int().positive().optional(),
      edit_target_id: z.uuid().optional(),
      document_selection: documentSelection,
      ...baseReferenceShape,
      version_id: z.string().uuid().optional(),
    })
    .strict()
    .refine((r) => !r.annotations || (r.version_id && !r.document_selection))
    .readonly(),
  z
    .object({ kind: z.literal('skill'), ...baseReferenceShape })
    .strict()
    .readonly(),
  z
    .object({
      kind: z.literal('conversation'),
      ...baseReferenceShape,
      message_id: z.string().min(1).max(255).optional(),
      quote: z.string().trim().min(1).max(8000).optional(),
      comment: z.string().max(2000).optional(),
      message_role: z.enum(['user', 'assistant']).optional(),
    })
    .strict()
    .refine((value) => {
      if (
        value.message_id === undefined &&
        value.quote === undefined &&
        value.comment === undefined &&
        value.message_role === undefined
      )
        return true
      return Boolean(value.message_id && value.quote)
    }, 'A quote requires a message and excerpt')
    .readonly(),
])

function rejectDuplicateReferences(
  references: readonly z.infer<typeof resourceContextReferenceSchema>[],
  context: z.RefinementCtx,
): void {
  const numbers = references
    .flatMap((r) =>
      r.kind === 'artifact' ? (r.annotations?.items.map((n) => n.number) ?? []) : [],
    )
    .sort((a, b) => a - b)
  if (numbers.some((n, i) => n !== i + 1))
    context.addIssue({ code: 'custom', message: 'Document notes must have consecutive numbers' })
  const identities = new Set<string>()
  references.forEach((reference, index) => {
    const identity = resourceContextReferenceKey(reference)
    if (identities.has(identity)) {
      context.addIssue({ code: 'custom', message: 'Duplicate resource reference', path: [index] })
    }
    identities.add(identity)
  })
}

export const resourceContextReferencesSchema = z
  .array(resourceContextReferenceSchema)
  .min(1)
  .max(MAX_RESOURCE_CONTEXT_REFERENCES)
  .superRefine(rejectDuplicateReferences)
  .readonly()

export const resourceContextResponseReferencesSchema = z
  .array(resourceContextReferenceSchema)
  .max(MAX_RESOURCE_CONTEXT_REFERENCES)
  .superRefine(rejectDuplicateReferences)
  .readonly()

export type ResourceContextReference = z.infer<typeof resourceContextReferenceSchema>
export type ResourceContextKind = ResourceContextReference['kind']

export type ResourceContextCandidate = ResourceContextReference & {
  readonly description?: string
}

export type AddResourceContextResult =
  | { readonly kind: 'added'; readonly refs: readonly ResourceContextReference[] }
  | { readonly kind: 'duplicate'; readonly refs: readonly ResourceContextReference[] }
  | { readonly kind: 'limit'; readonly refs: readonly ResourceContextReference[] }

function versionId(reference: ResourceContextReference): string {
  return reference.kind === 'artifact' ? (reference.version_id ?? '') : ''
}

export function resourceContextReferenceKey(reference: ResourceContextReference): string {
  if (reference.kind === 'conversation' && reference.message_id) {
    return JSON.stringify([reference.kind, reference.id, reference.message_id, reference.quote])
  }
  return `${reference.kind}:${reference.id}:${versionId(reference)}`
}

export function parseResourceContextReferences(value: unknown) {
  return resourceContextReferencesSchema.safeParse(value)
}

export function addResourceContextReference(
  refs: readonly ResourceContextReference[],
  reference: ResourceContextReference,
): AddResourceContextResult {
  const key = resourceContextReferenceKey(reference)
  if (refs.some((current) => resourceContextReferenceKey(current) === key)) {
    return { kind: 'duplicate', refs }
  }
  if (refs.length >= MAX_RESOURCE_CONTEXT_REFERENCES) return { kind: 'limit', refs }
  return { kind: 'added', refs: [...refs, reference] }
}

export function removeResourceContextReference(
  refs: readonly ResourceContextReference[],
  reference: ResourceContextReference,
): readonly ResourceContextReference[] {
  const key = resourceContextReferenceKey(reference)
  return refs.filter((current) => resourceContextReferenceKey(current) !== key)
}

export function resourceContextMetadata(refs: readonly ResourceContextReference[]): {
  readonly resource_context: readonly ResourceContextReference[]
} {
  const parsed = resourceContextReferencesSchema.parse(refs)
  return { resource_context: parsed }
}

export function mergeResourceContextMetadata(
  existing: Readonly<Record<string, unknown>>,
  refs: readonly ResourceContextReference[],
): Readonly<Record<string, unknown>> {
  if (refs.length === 0) {
    const { resource_context: _removed, ...remaining } = existing
    void _removed
    return remaining
  }
  return { ...existing, ...resourceContextMetadata(refs) }
}
