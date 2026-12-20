import { z } from 'zod'
import { parseAppearanceRecord, type Appearance } from '@moldy/moldy-character/appearance'
import { apiFetch } from './api-client'

export * from '@moldy/moldy-character/appearance'

const uuid = z.guid()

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
