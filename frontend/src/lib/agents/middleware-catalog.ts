import type { MiddlewareRegistryItem } from '@/lib/types'

export function middlewareTypesMissingFromCatalog(
  selectedTypes: Iterable<string>,
  catalog: readonly MiddlewareRegistryItem[] | undefined,
): string[] {
  if (!catalog) return []
  const listed = new Set(catalog.map((item) => item.type))
  return Array.from(selectedTypes).filter((type) => !listed.has(type))
}
