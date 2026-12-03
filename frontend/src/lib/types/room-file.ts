import { z } from 'zod'
import { roomTimelineAuthor } from '@/lib/ag-ui/room-types'

export const ROOM_FILE_MAX_BYTES = 256 * 1024

export const roomFileVersion = z.strictObject({
  id: z.guid(),
  file_id: z.guid(),
  version: z.number().int().positive(),
  name: z.string().min(1).refine(isRoomFileName),
  media_type: z.enum(['text/plain', 'text/markdown']),
  byte_size: z.number().int().min(0).max(ROOM_FILE_MAX_BYTES),
  sha256: z.string().regex(/^[0-9a-f]{64}$/),
  created_at: z.string().refine((value) => Number.isFinite(Date.parse(value))),
})

export const roomCandidateFileList = z.strictObject({ items: z.array(roomFileVersion) })
const fileProvenance = z.strictObject({
  source_kind: z.enum(['reference', 'shared_result']),
  author: roomTimelineAuthor.nullable(),
  related_assignment_id: z.guid().nullable(),
  can_revoke: z.boolean(),
})
export const publicRoomFileVersion = roomFileVersion.extend(fileProvenance.shape)
export const roomFileList = z.strictObject({ items: z.array(publicRoomFileVersion) })
export type RoomFileVersion = z.infer<typeof roomFileVersion> &
  Partial<z.infer<typeof fileProvenance>>
export type RoomFileList = z.infer<typeof roomFileList>

export function isRoomFileName(name: string): boolean {
  return (
    Array.from(name).length <= 120 &&
    !name.startsWith('.') &&
    name.trim() === name &&
    !name.includes('/') &&
    !name.includes('\\') &&
    !name.includes(':') &&
    !/\p{C}/u.test(name) &&
    /\.(?:txt|md)$/i.test(name)
  )
}
