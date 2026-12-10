interface MessageLike {
  readonly role?: unknown
  readonly content?: unknown
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function extractMessageText(content: unknown): string {
  if (typeof content === 'string') return content
  if (!Array.isArray(content)) return ''
  return content
    .map((part) => {
      if (typeof part === 'string') return part
      if (isRecord(part) && part.type === 'text' && typeof part.text === 'string') {
        return part.text
      }
      return ''
    })
    .filter(Boolean)
    .join('\n')
}

export function collectUserHistory(messages: unknown): string[] {
  if (!Array.isArray(messages)) return []
  const history: string[] = []
  for (const message of messages) {
    if (!isRecord(message) || (message as MessageLike).role !== 'user') continue
    const text = extractMessageText((message as MessageLike).content).trim()
    if (!text) continue
    if (
      isRecord(message.metadata) &&
      isRecord(message.metadata.custom) &&
      message.metadata.custom.isInboxInput === true
    )
      continue
    if (history[history.length - 1] === text) continue
    history.push(text)
  }
  return history
}

export function caretOnFirstLine(value: string, selectionStart: number): boolean {
  return !value.slice(0, selectionStart).includes('\n')
}

export function caretOnLastLine(value: string, selectionEnd: number): boolean {
  return !value.slice(selectionEnd).includes('\n')
}

export function stepHistoryIndex(
  historyLength: number,
  index: number,
  direction: 'up' | 'down',
): number | null {
  if (historyLength === 0) return null
  if (direction === 'up') {
    const next = index + 1
    return next < historyLength ? next : null
  }
  if (index <= -1) return null
  return index - 1
}

export function historyItemAt(history: readonly string[], index: number): string | null {
  if (index < 0 || index >= history.length) return null
  return history[history.length - 1 - index]
}
