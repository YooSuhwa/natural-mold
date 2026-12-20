import { ApiError } from '@/lib/api/errors'

export function conversationAccessDenied(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    ([401, 403, 404].includes(error.status) ||
      (error.status === 409 && error.code === 'no_organization'))
  )
}
