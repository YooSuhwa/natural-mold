import { submitRoomCommand } from '@/lib/ag-ui/room-client'

export interface RoomMetadataInput {
  field: 'name' | 'purpose' | 'instructions'
  text: string
  fileVersionIds?: string[]
  expectedVersion: number
}

/** Settings can submit these two protected text commands, using the verified room transport. */
export async function submitRoomMetadata(
  roomId: string,
  input: RoomMetadataInput,
  clientRequestId: string,
  signal: AbortSignal,
): Promise<void> {
  const { field, text, expectedVersion } = input
  const command =
    field === 'instructions'
      ? {
          operation: 'room_instructions' as const,
          text,
          expectedVersion,
          ...(input.fileVersionIds !== undefined && { fileVersionIds: input.fileVersionIds }),
        }
      : { operation: 'room_metadata' as const, field, text, expectedVersion }
  await submitRoomCommand(roomId, command, clientRequestId, signal)
}
