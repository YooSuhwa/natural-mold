import { z } from 'zod'

export const EDITOR_PROTOCOL = 1

export interface DocumentCapabilities {
  formats: Record<string, string>
  conversions?: Record<string, string[]>
  read_v2?: boolean
  revisions?: boolean
  editor_protocol?: number
  editors?: Record<
    string,
    {
      view: boolean
      select: boolean
      edit: boolean
      max_bytes: number
      operations: string[]
      conversions: string[]
    }
  >
}

export function editorFor(capabilities: DocumentCapabilities | undefined, extension: string) {
  if (!capabilities?.revisions || capabilities.editor_protocol !== EDITOR_PROTOCOL) return
  return capabilities.editors?.[extension.replace(/^\./, '').toLowerCase()]
}

const offset = z.number().int().nonnegative()
const selection = z
  .strictObject({ kind: z.literal('text'), start: offset, end: offset })
  .refine((s) => s.start < s.end)
const envelope = {
  protocol: z.literal(EDITOR_PROTOCOL),
  session_id: z.uuid(),
  seq: z.int().positive(),
  request_id: z.uuid(),
}
const editorEvent = z.discriminatedUnion('type', [
  z.strictObject({ ...envelope, type: z.literal('READY'), payload: z.null() }),
  z.strictObject({
    ...envelope,
    type: z.literal('EXPORT_RESULT'),
    payload: z.string().max(4 * 1024 ** 2),
  }),
  z.strictObject({ ...envelope, type: z.literal('SAVE'), payload: z.null() }),
  z.strictObject({ ...envelope, type: z.literal('DIRTY'), payload: z.boolean() }),
  z.strictObject({
    ...envelope,
    type: z.literal('SELECTION_CHANGED'),
    payload: selection.nullable(),
  }),
  z.strictObject({
    ...envelope,
    type: z.literal('ERROR'),
    payload: z.strictObject({ code: z.string().max(64) }),
  }),
])

export type EditorEvent = z.infer<typeof editorEvent>

// Use only on a dedicated port bound to the verified sandbox document.
export function receiveEditorEvents(sessionId: string, onEvent: (event: EditorEvent) => void) {
  let next = 1
  let disposed = false
  return {
    receive(input: unknown) {
      if (disposed) return
      const event = editorEvent.safeParse(input)
      if (!event.success || event.data.seq !== next || event.data.session_id !== sessionId) return
      next++
      onEvent(event.data)
    },
    dispose() {
      disposed = true
    },
  }
}
