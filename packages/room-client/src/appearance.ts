import { z } from 'zod'
import { parseAppearanceRecord, type Appearance } from '@moldy/moldy-character/appearance'
import { apiFetch, apiUpload } from './api-client'

export * from '@moldy/moldy-character/appearance'

const uuid = z.guid()
const imageEtag = z.string().min(1)
const version = z.number().int().nonnegative()

const avatarUpload = z.object({
  image_url: z.string().nullable(),
  image_source: z.enum(['3d', 'generated']),
  image_appearance_version: version,
  image_capture_version: version,
  image_etag: imageEtag,
  previous_image_etag: imageEtag,
  updated_at: z.string(),
  previous_updated_at: z.string(),
})

const agentImage = z.object({
  image_source: z.string().nullish(),
  image_appearance_version: version.nullish(),
  image_capture_version: version.nullish(),
})

export type AgentAvatarUpload = z.infer<typeof avatarUpload>
export type AgentImageState = z.infer<typeof agentImage>

export interface AgentAvatarUploadRequest {
  image: Blob
  appearanceVersion: number
  captureVersion: number
  imageEtag: string
}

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

export async function uploadAgentAvatar(
  roomId: string, agentId: string, upload: AgentAvatarUploadRequest, signal?: AbortSignal,
) {
  const form = new FormData()
  form.append('file', upload.image, 'avatar.png')
  form.append('appearance_version', String(upload.appearanceVersion))
  form.append('capture_version', String(upload.captureVersion))
  form.append('source_room_id', uuid.parse(roomId))
  const value = await apiUpload<unknown>(
    '/api/agents/' + uuid.parse(agentId) + '/image', form, signal, undefined, 'PUT', upload.imageEtag,
  )
  return avatarUpload.parse(value)
}

export async function readAgentImage(agentId: string, signal?: AbortSignal) {
  const value = await apiFetch<unknown>('/api/agents/' + uuid.parse(agentId), { signal, cache: 'no-store' })
  return agentImage.parse(value)
}
