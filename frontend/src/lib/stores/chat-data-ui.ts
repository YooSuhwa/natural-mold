import type { UIDataItem } from '@/lib/types/ui-data'

export type DataUIByMessageId = Record<string, UIDataItem[]>

export function upsertMessageDataUI(
  current: DataUIByMessageId,
  key: string,
  item: UIDataItem,
): DataUIByMessageId {
  const existing = current[key] ?? []
  return { ...current, [key]: [...existing, item] }
}
