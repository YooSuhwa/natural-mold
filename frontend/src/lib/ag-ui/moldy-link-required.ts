import { ApiError } from '@/lib/api/errors'
import { composerRefsSchema } from './composer-refs'
import type { MainContext } from './moldy-agent-input'

export type LinkRequired = {
  recipient?: { id: string; revision: string }
  main: MainContext
  conversation: string
  target: string
  revision: string
}

type Listener = (value: LinkRequired) => void
const listeners = new Set<Listener>()

export function onLinkRequired(listener: Listener) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function announceLinkRequired(
  error: unknown,
  main: MainContext | undefined,
  conversation: string,
  refs: unknown,
) {
  if (
    !main ||
    !(error instanceof ApiError) ||
    error.status !== 409 ||
    error.code !== 'MOLDY_LINK_REQUIRED'
  )
    return
  const position = error.details?.position
  if (typeof position !== 'number' || !Number.isInteger(position)) return
  const parsed = composerRefsSchema.safeParse(refs)
  if (!parsed.success) return
  const part = parsed.data.segments[position]
  if (!part || !('ref' in part)) return
  const binding = parsed.data.bindings.find((b) => b.key === part.ref)
  if (binding?.kind !== 'mcp_tool') return
  for (const listener of listeners)
    listener({ main, conversation, target: binding.id, revision: binding.revision })
}

export function requestSkillReview(
  value: LinkRequired & { recipient: { id: string; revision: string } },
) {
  for (const listener of listeners) listener(value)
}
