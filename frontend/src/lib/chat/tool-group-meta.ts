const TOOL_LABEL_KEYS: Readonly<Record<string, string>> = {
  research_search: 'webSearch',
  tavily_search: 'webSearch',
  web_search: 'webSearch',
  naver_search_blog: 'naverBlog',
  naver_search_news: 'naverNews',
  naver_search_image: 'naverImage',
  naver_search_shop: 'naverShop',
  naver_search_local: 'naverLocal',
  google_search_web: 'googleSearch',
  google_search_image: 'googleImage',
  google_search_news: 'googleNews',
  naver_blog_search: 'naverBlog',
  naver_news_search: 'naverNews',
  google_search: 'googleSearch',
  google_news_search: 'googleNews',
  read_file: 'readFile',
  write_file: 'writeFile',
  edit_file: 'editFile',
}

export function toolGroupLabelKey(toolName: string): string | null {
  return TOOL_LABEL_KEYS[toolName] ?? null
}

const SEARCH_TOOLS: ReadonlySet<string> = new Set([
  'research_search',
  'tavily_search',
  'web_search',
  'naver_search_blog',
  'naver_search_news',
  'naver_search_image',
  'naver_search_shop',
  'naver_search_local',
  'google_search_web',
  'google_search_image',
  'google_search_news',
  'naver_blog_search',
  'naver_news_search',
  'google_search',
  'google_news_search',
])

export function isSearchTool(toolName: string): boolean {
  return SEARCH_TOOLS.has(toolName)
}

const NON_GROUPABLE_TOOLS: ReadonlySet<string> = new Set(['ask_user', 'ask_clarifying_question'])

export function isGroupableTool(toolName: string): boolean {
  return !NON_GROUPABLE_TOOLS.has(toolName)
}

const CHILD_LABEL_ARG_KEYS = [
  'query',
  'q',
  'file_path',
  'path',
  'url',
  'expression',
  'keyword',
  'date',
  'timezone',
  'command',
  'name',
] as const

function shortenLabel(value: string): string {
  const trimmed = value.trim().replace(/\s+/g, ' ')
  return trimmed.length > 48 ? `${trimmed.slice(0, 47)}…` : trimmed
}

function firstScalar(value: unknown): string | null {
  if (typeof value === 'string') return value.trim() || null
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (Array.isArray(value)) {
    for (const item of value) {
      const scalar = firstScalar(item)
      if (scalar) return scalar
    }
    return null
  }
  if (value && typeof value === 'object') {
    for (const item of Object.values(value)) {
      const scalar = firstScalar(item)
      if (scalar) return scalar
    }
  }
  return null
}

function resultPreview(result: unknown): string | null {
  if (typeof result !== 'string') return null
  const text = result.trim()
  if (!text) return null
  if (text.startsWith('{') || text.startsWith('[')) {
    try {
      const scalar = firstScalar(JSON.parse(text))
      if (scalar) return shortenLabel(scalar)
    } catch {}
  }
  const firstLine = text.split('\n').find((line) => line.trim().length > 0)
  return firstLine ? shortenLabel(firstLine) : null
}

export function toolCallChildLabel(
  args: Record<string, unknown> | undefined,
  result: unknown,
): string | null {
  for (const key of CHILD_LABEL_ARG_KEYS) {
    const value = args?.[key]
    if (typeof value === 'string' && value.trim()) return shortenLabel(value)
  }
  for (const value of Object.values(args ?? {})) {
    if (typeof value === 'string' && value.trim()) return shortenLabel(value)
  }
  return resultPreview(result)
}
