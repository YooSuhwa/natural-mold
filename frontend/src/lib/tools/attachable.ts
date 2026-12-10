import type { RegistrationState } from '@/lib/types/approval'

export function attachable<T extends { id: string; registration_state?: RegistrationState }>(
  rows: readonly T[],
  keep?: ReadonlySet<string>,
): T[] {
  return rows.filter(
    (row) => (row.registration_state ?? 'approved') === 'approved' || !!keep?.has(row.id),
  )
}
