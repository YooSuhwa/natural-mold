import type { RequestBox } from '@/lib/types/access-request'

export const accessRequestQueryKeys = {
  all: ['access-requests'] as const,
  box: (box: RequestBox, cursor: string | null) => ['access-requests', box, cursor] as const,
}
