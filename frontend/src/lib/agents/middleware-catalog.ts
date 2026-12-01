import type { MiddlewareRegistryItem } from '@/lib/types'

/**
 * Selected middleware types the catalog does not list: the types the runtime adds itself
 * (summarization, todo_list, filesystem, ...) or ones it no longer knows. An agent can still
 * have them saved and a save sends them back, so the editors show them to be removed. None
 * until the catalog has loaded, so a loading editor does not show every saved type here.
 */
export function middlewareTypesMissingFromCatalog(
  selectedTypes: Iterable<string>,
  catalog: readonly MiddlewareRegistryItem[] | undefined,
): string[] {
  if (!catalog) return []
  const listed = new Set(catalog.map((item) => item.type))
  return Array.from(selectedTypes).filter((type) => !listed.has(type))
}
