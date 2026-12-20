import type { Appearance } from '@moldy/moldy-character/appearance'
import { apiFetch, apiUpload } from './client'
import type { BuilderConversation, BuilderSession } from '@/lib/types'

export interface BuilderAvatarUploadRequest {
  cardId: string
  proposalRevision: number
  appearance: Appearance
  captureVersion: number
  image: Blob
}

export interface BuilderAvatarUpload {
  upload_id: string
  capture_version: number
}

export interface BuilderRoomReturn {
  room_id: string
  task_id: string
  request_id: string
  agent_id: string | null
  open: boolean
  own_request: boolean
  message_id: string
  confirmation_key: string | null
  new_work_key: string | null
  message: string | null
}

export const builderApi = {
  start: (
    userRequest: string,
    clientRequestId?: string,
    signal?: AbortSignal,
    roomOrigin?: { room_id: string; task_id: string },
  ) =>
    apiFetch<BuilderSession>('/api/builder', {
      method: 'POST',
      signal,
      body: JSON.stringify({
        user_request: userRequest,
        client_request_id: clientRequestId,
        room_origin: roomOrigin,
      }),
    }),

  getSession: (sessionId: string, signal?: AbortSignal) =>
    apiFetch<BuilderSession>(`/api/builder/${encodeURIComponent(sessionId)}`, { signal }),

  roomReturn: (sessionId: string, signal?: AbortSignal) =>
    apiFetch<BuilderRoomReturn>(`/api/builder/${encodeURIComponent(sessionId)}/room-return`, {
      signal,
    }),

  uploadAvatar: (sessionId: string, upload: BuilderAvatarUploadRequest, signal?: AbortSignal) => {
    const form = new FormData()
    form.append('file', upload.image, 'avatar.png')
    form.append('card_id', upload.cardId)
    form.append('proposal_revision', String(upload.proposalRevision))
    form.append('appearance', JSON.stringify(upload.appearance))
    form.append('capture_version', String(upload.captureVersion))
    return apiUpload<BuilderAvatarUpload>(
      `/api/builder/${encodeURIComponent(sessionId)}/avatar`,
      form,
      signal,
      undefined,
      'PUT',
    )
  },

  bindConversation: (sessionId: string, signal?: AbortSignal) =>
    apiFetch<BuilderConversation>(`/api/builder/${encodeURIComponent(sessionId)}/conversation`, {
      method: 'PUT',
      signal,
    }),
}
