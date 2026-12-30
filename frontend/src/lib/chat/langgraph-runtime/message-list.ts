const THREAD_MESSAGE_TURN_ID_SEPARATOR = '::moldy-turn-'

export function stableString(value: unknown): string {
  if (value === undefined) return ''
  try {
    const seen = new WeakSet<object>()
    return JSON.stringify(value, (key, nestedValue: unknown) => {
      if (key === 'createdAt') return undefined
      if (typeof nestedValue === 'object' && nestedValue !== null) {
        if (seen.has(nestedValue)) return undefined
        seen.add(nestedValue)
      }
      return nestedValue
    })
  } catch {
    return String(value)
  }
}

export function sourceMessageIdFromThreadMessageId(messageId: unknown): string | null {
  if (typeof messageId !== 'string' || messageId.length === 0) return null
  const separatorIndex = messageId.lastIndexOf(THREAD_MESSAGE_TURN_ID_SEPARATOR)
  if (separatorIndex < 0) return messageId
  const suffix = messageId.slice(separatorIndex + THREAD_MESSAGE_TURN_ID_SEPARATOR.length)
  return /^\d+$/.test(suffix) ? messageId.slice(0, separatorIndex) : messageId
}
