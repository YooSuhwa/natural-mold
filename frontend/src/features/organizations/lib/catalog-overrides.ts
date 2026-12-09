import type { CatalogItemView, CatalogOverride } from '@/lib/types/org-governance'

export function nextOverrides(
  items: readonly CatalogItemView[],
  target: CatalogItemView,
  enabled: boolean,
): CatalogOverride[] {
  return items.flatMap((item) => {
    const isTarget = item.type === target.type && item.id === target.id
    const on = isTarget ? enabled : item.organization_enabled
    return on ? [] : [{ type: item.type, id: item.id, enabled: false }]
  })
}
