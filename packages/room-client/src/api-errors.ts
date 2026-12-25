
export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly code: string,
    message: string,
    public readonly details: Record<string, unknown> | null = null,
    public readonly requestId: string | null = null,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

type ApiErrorBodyShape = {
  error?: { code?: string; message?: string; details?: unknown }
  detail?: { code?: string; message?: string } | string
  code?: string
  message?: string
}

interface ReadOptions {
  fallbackCode: string
  fallbackMessage?: string
  /** ``true`` ⇒ read via ``response.clone()`` so the original body stream
   *  is left for a downstream consumer (SSE parser does this). */
  clone?: boolean
}

export async function parseApiErrorBody(
  response: Response,
  { clone = false }: { clone?: boolean } = {},
): Promise<{
  code: string | null
  message: string | null
  details: Record<string, unknown> | null
}> {
  const source = clone ? response.clone() : response
  const body = (await source.json().catch(() => ({}))) as ApiErrorBodyShape

  const detail = body.error ?? body.detail ?? null
  let code: string | undefined
  let message: string | undefined

  if (detail && typeof detail === 'object') {
    code = detail.code
    message = detail.message
  } else if (typeof detail === 'string') {
    message = detail
  }

  const rawDetails = body.error?.details
  return {
    code: code ?? body.code ?? null,
    message: message ?? body.message ?? null,
    details:
      rawDetails && typeof rawDetails === 'object' && !Array.isArray(rawDetails)
        ? (rawDetails as Record<string, unknown>)
        : null,
  }
}

export async function readApiErrorBody(
  response: Response,
  { fallbackCode, fallbackMessage, clone = false }: ReadOptions,
): Promise<{ code: string; message: string; details: Record<string, unknown> | null }> {
  const { code, message, details } = await parseApiErrorBody(response, { clone })
  return {
    code: code ?? fallbackCode,
    message: message ?? fallbackMessage ?? response.statusText,
    details,
  }
}

export async function throwApiError(response: Response, fallbackCode: string): Promise<never> {
  const { code, message, details } = await readApiErrorBody(response, { fallbackCode })
  throw new ApiError(
    response.status,
    code,
    message,
    details,
    response.headers.get('X-Request-Id'),
  )
}
