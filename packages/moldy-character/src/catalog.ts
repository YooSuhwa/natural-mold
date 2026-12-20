import { CATALOG_ITEMS } from "./catalog.generated";

export type CatalogItem = (typeof CATALOG_ITEMS)[number];
export type Slot = CatalogItem["slot"];

export function itemsFor(slot: Slot, options: { includeHidden?: boolean } = {}): CatalogItem[] {
  return CATALOG_ITEMS.filter((item) => item.slot === slot && (options.includeHidden || !item.hidden));
}
