import { apiFetchResponse, throwApiError } from './client'

export async function readToolDetail<T>(path: string) {
  const response = await apiFetchResponse(path)
  if (!response.ok) await throwApiError(response, 'UNKNOWN_ERROR')
  const detail: T = await response.json()
  return { detail, tierVersion: response.headers.get('ETag') }
}
