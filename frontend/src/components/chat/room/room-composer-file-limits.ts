import { ROOM_INSTRUCTION_FILE_LIMIT, ROOM_POST_LIMITS } from '@/lib/ag-ui/room-command-limits'

export function roomComposerFileLimits(
  visibleInstructionVersionIds: readonly string[] | undefined,
  selectedVersionIds: readonly string[],
  candidateVersionId?: string,
): { visibleVersionCount: number; violation: 'fileLimit' | 'combinedFileLimit' | undefined } {
  const selected = new Set(selectedVersionIds.map((id) => id.toLowerCase()))
  if (candidateVersionId !== undefined) selected.add(candidateVersionId.toLowerCase())
  const visible = new Set(selected)
  for (const id of visibleInstructionVersionIds ?? []) visible.add(id.toLowerCase())

  const visibleVersionCount = visible.size
  if (selected.size > ROOM_POST_LIMITS.files) return { visibleVersionCount, violation: 'fileLimit' }
  if (visibleVersionCount > ROOM_INSTRUCTION_FILE_LIMIT)
    return { visibleVersionCount, violation: 'combinedFileLimit' }
  return { visibleVersionCount, violation: undefined }
}
