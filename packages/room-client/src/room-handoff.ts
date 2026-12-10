import { z } from 'zod'

const id = z.guid().toLowerCase()

export const roomHandoff = z.strictObject({
  resultId: id,
  version: z.number().int().positive(),
  materials: z
    .array(z.strictObject({ resultId: id, version: z.number().int().positive() }))
    .max(15)
    .optional(),
  purpose: z.enum(['investigate', 'draft', 'review', 'aggregate']),
})
