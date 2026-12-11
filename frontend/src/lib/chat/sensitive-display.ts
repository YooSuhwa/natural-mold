const SAFE_DISPLAY_KEYS = new Set([
  'cache_creation_tokens',
  'cache_read_tokens',
  'completion_tokens',
  'credential_id',
  'estimated_cost',
  'input_token_details',
  'input_tokens',
  'output_token_details',
  'output_tokens',
  // Connection requirement flag (boolean only): whether the owner already has a credential.
  'owner_has_credential',
  'prompt_tokens',
  'total_tokens',
  'token_count',
  'usage',
  'usage_metadata',
])

const SENSITIVE_KEY_SOURCE =
  'authorization|credential|cookie|passwd|password|api[_-]?key|secret|token|access[_-]?key|refresh[_-]?token|client[_-]?secret|private[_-]?key'
const SENSITIVE_KEY_PATTERN = new RegExp(`(?:^|[_-])(?:${SENSITIVE_KEY_SOURCE})(?:$|[_-])`, 'i')
const SENSITIVE_ASSIGNMENT_PATTERN =
  /\b([\w-]{1,64})(["']?\s*[:=]\s*["']?(?:Bearer\s+)?)([^"',}\]\s]+)(["']?)/gi
const BEARER_TOKEN_PATTERN = /\b(Bearer\s+)([A-Za-z0-9._~+/=-]+)/gi

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function isSensitiveDisplayKey(key: string): boolean {
  const normalized = key
    .trim()
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .replace(/([A-Z])([A-Z][a-z])/g, '$1_$2')
    .toLowerCase()
  return !SAFE_DISPLAY_KEYS.has(normalized) && SENSITIVE_KEY_PATTERN.test(normalized)
}

export function redactSensitiveText(text: string): string {
  return text
    .replace(SENSITIVE_ASSIGNMENT_PATTERN, (match, key, sep, _value, end) =>
      isSensitiveDisplayKey(key) ? `${key}${sep}<redacted>${end}` : match,
    )
    .replace(BEARER_TOKEN_PATTERN, '$1<redacted>')
}

function redactSensitiveValue(value: unknown): unknown {
  if (typeof value === 'string') return redactSensitiveText(value)
  if (Array.isArray(value)) return value.map((item) => redactSensitiveValue(item))
  if (isRecord(value)) return redactSensitiveRecord(value)
  return value
}

export function redactSensitiveRecord(args: Record<string, unknown>): Record<string, unknown> {
  const headerName = args.name ?? args.key ?? args.header
  const sensitiveHeader = typeof headerName === 'string' && isSensitiveDisplayKey(headerName)
  return Object.fromEntries(
    Object.entries(args).map(([key, value]) => [
      key,
      isSensitiveDisplayKey(key) || (sensitiveHeader && key === 'value')
        ? '<redacted>'
        : redactSensitiveValue(value),
    ]),
  )
}
