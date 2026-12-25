import { http, HttpResponse } from 'msw'
import type { Agent, AgentUpdateRequest } from '@/lib/types'
import { server } from '../setup'
import { mockAgent, mockToolList } from './fixtures'

const API = 'http://localhost:8001'
export const AVATAR_AGENT_ID = '0b6f1d2e-4c1a-4a52-9f0e-3d2c1b0a9f8e'

export function stamp(second: number) {
  return `2026-12-20T00:00:${String(second).padStart(2, '0')}.000001Z`
}

export function etagOf(updatedAt: string) {
  return `"${updatedAt.replace('Z', '+00:00')}"`
}

export async function formFields(request: Request) {
  const body = await request.text()
  const fields = new Map<string, string>()
  const part = /name="([^"]+)"(?:; filename="[^"]*")?\r\n(?:[^\r\n]+\r\n)*\r\n([^\r]*)/g
  for (const match of body.matchAll(part)) fields.set(match[1], match[2])
  return fields
}

export interface AvatarServerOptions {
  version?: number
  appearance?: Record<string, string> | null
  imageSource?: '3d' | 'generated' | null
  hasImage?: boolean
  imageVersion?: number | null
  imageCaptureVersion?: number | null
  canEdit?: boolean
  withImageEtag?: boolean
}

export function startAvatarServer(options: AvatarServerOptions = {}) {
  const state = {
    clock: 1,
    updatedAt: stamp(1),
    version: options.version ?? 2,
    appearance: options.appearance ?? null,
    imageSource: options.imageSource === undefined ? '3d' : options.imageSource,
    hasImage: options.hasImage ?? true,
    imageVersion:
      options.imageVersion === undefined ? (options.version ?? 2) : options.imageVersion,
    imageCaptureVersion:
      options.imageCaptureVersion === undefined ? 1 : options.imageCaptureVersion,
    canEdit: options.canEdit ?? true,
    withImageEtag: options.withImageEtag ?? true,
    uploads: [] as Map<string, string>[],
    uploadHeaders: [] as (string | null)[],
    uploadError: null as { status: number; code: string } | null,
    conflicts: 0,
    log: [] as string[],
    listReads: 0,
    summaryReads: 0,
    detailReads: 0,
    appearanceReads: 0,
    loseUploadResponse: false,
    uploadAnswer: Promise.resolve(),
    settings: {} as Partial<Agent>,
    toolIds: mockAgent.tools.map((tool) => tool.id),
    detailUnreadable: false,
    detailError: null as { status: number; code: string } | null,
    detailAnswer: Promise.resolve(),
    loseSaveResponse: false,
    saveAnswer: Promise.resolve(),
    saveError: null as number | null,
    saveErrorCode: undefined as string | undefined,
  }
  const bump = () => {
    state.clock += 1
    state.updatedAt = stamp(state.clock)
  }
  const imageUrl = () =>
    state.hasImage ? `/api/agents/${AVATAR_AGENT_ID}/image?v=${state.clock}` : null
  const agent = (): Agent => ({
    ...mockAgent,
    ...state.settings,
    id: AVATAR_AGENT_ID,
    tools: mockToolList.filter((tool) => state.toolIds.includes(tool.id)),
    required_link_ids: state.settings.required_link_ids?.filter((id) => state.toolIds.includes(id)),
    image_url: imageUrl(),
    image_source: state.imageSource,
    image_appearance_version: state.imageVersion,
    image_capture_version: state.imageCaptureVersion,
    updated_at: state.updatedAt,
  })
  const record = () => ({
    agent_id: AVATAR_AGENT_ID,
    version: state.version,
    appearance: state.appearance,
    can_edit: state.canEdit,
    ...(state.canEdit && state.withImageEtag ? { image_etag: etagOf(state.updatedAt) } : {}),
  })
  server.use(
    http.get(`${API}/api/agents/${AVATAR_AGENT_ID}/appearance`, () => {
      state.appearanceReads += 1
      return HttpResponse.json(record())
    }),
    http.put(`${API}/api/agents/${AVATAR_AGENT_ID}/appearance`, async ({ request }) => {
      state.log.push('appearance')
      const body = (await request.json()) as {
        expected_version: number
        appearance: Record<string, string> | null
      }
      if (body.expected_version !== state.version)
        return HttpResponse.json({ error: { code: 'OFFICE_APPEARANCE_CONFLICT' } }, { status: 409 })
      state.version += 1
      state.appearance = body.appearance
      return HttpResponse.json(record())
    }),
    http.put(`${API}/api/agents/${AVATAR_AGENT_ID}/image`, async ({ request }) => {
      state.log.push('image')
      const form = await formFields(request)
      state.uploadHeaders.push(request.headers.get('If-Match'))
      if (state.uploadError)
        return HttpResponse.json(
          { error: { code: state.uploadError.code } },
          { status: state.uploadError.status },
        )
      if (request.headers.get('If-Match') !== etagOf(state.updatedAt)) {
        state.conflicts += 1
        return HttpResponse.json({ error: { code: 'stale_version' } }, { status: 409 })
      }
      if (Number(form.get('appearance_version')) !== state.version)
        return HttpResponse.json({ error: { code: 'OFFICE_APPEARANCE_CONFLICT' } }, { status: 409 })
      if (state.imageSource !== '3d' && state.hasImage && form.get('replace_generated') !== 'true')
        return HttpResponse.json({ error: { code: 'GENERATED_IMAGE_KEPT' } }, { status: 409 })
      const previous = state.updatedAt
      bump()
      state.uploads.push(form)
      state.hasImage = true
      state.imageSource = '3d'
      state.imageVersion = state.version
      state.imageCaptureVersion = Number(form.get('capture_version'))
      const image = {
        image_url: imageUrl(),
        image_source: '3d',
        image_appearance_version: state.imageVersion,
        image_capture_version: state.imageCaptureVersion,
        image_etag: etagOf(state.updatedAt),
        previous_image_etag: etagOf(previous),
        updated_at: state.updatedAt,
        previous_updated_at: previous,
      }
      await state.uploadAnswer
      if (state.loseUploadResponse) return HttpResponse.error()
      return HttpResponse.json(image)
    }),
    http.put(`${API}/api/agents/${AVATAR_AGENT_ID}`, async ({ request }) => {
      if (state.saveError)
        return HttpResponse.json(
          { error: { code: state.saveErrorCode } },
          { status: state.saveError },
        )
      if (request.headers.get('If-Match') !== `"${state.updatedAt}"`)
        return HttpResponse.json({ error: { code: 'stale_version' } }, { status: 409 })
      const { tool_ids: toolIds, ...sent } = (await request.json()) as AgentUpdateRequest
      if (toolIds) state.toolIds = toolIds
      state.settings = { ...state.settings, ...(sent as Partial<Agent>) }
      bump()
      const saved = agent()
      await state.saveAnswer
      if (state.loseSaveResponse) return HttpResponse.error()
      return HttpResponse.json(saved)
    }),
    http.get(`${API}/api/agents/summary`, () => {
      state.summaryReads += 1
      return HttpResponse.json([])
    }),
    http.get(`${API}/api/agents/${AVATAR_AGENT_ID}`, async () => {
      state.detailReads += 1
      if (state.detailUnreadable) return HttpResponse.error()
      if (state.detailError)
        return HttpResponse.json(
          { error: { code: state.detailError.code } },
          { status: state.detailError.status },
        )
      const read = agent()
      await state.detailAnswer
      return HttpResponse.json(read)
    }),
    http.get(`${API}/api/agents`, () => {
      state.listReads += 1
      return HttpResponse.json([agent()])
    }),
  )
  return { state, bump, agent }
}
