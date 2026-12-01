function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function textContentFromMessageContent(content: unknown): string | null {
  if (typeof content === 'string') return content
  if (!Array.isArray(content)) return null
  const text = content
    .map((part) => {
      if (typeof part === 'string') return part
      if (!isRecord(part)) return ''
      return part.type === 'text' && typeof part.text === 'string' ? part.text : ''
    })
    .join('')
  return text
}
