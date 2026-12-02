import type { Context } from '@ag-ui/core'
import type { UseAgUiRuntimeOptions } from '@assistant-ui/react-ag-ui'

// Only contexts minted for a first-party composer turn can replace the SDK's local IDs.
const composerIds = new WeakMap<Context, string>()
const consonants = 'bcdfghjklmnpqrtv'

export function newWebCommandId(): string {
  // Preserve UUIDv4 entropy without rendering number sequences or name-like syllables.
  const digits = crypto.randomUUID().replaceAll('-', '')
  return 'moldy-' + digits.replace(/[\da-f]/g, (digit) => consonants[parseInt(digit, 16)])
}

export const webComposerContext: NonNullable<UseAgUiRuntimeOptions['getRunContext']> = ({
  messages,
  runConfig,
}) => {
  if (messages.at(-1)?.role !== 'user' || runConfig?.custom?.moldy) return []
  const entry = { description: 'Moldy web command', value: newWebCommandId() }
  composerIds.set(entry, entry.value)
  return [entry]
}

export function composerCommandId(context: readonly Context[] | undefined): string | undefined {
  for (const entry of context ?? []) {
    const id = composerIds.get(entry)
    if (id) return id
  }
}
