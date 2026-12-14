export const manners = ["tidy", "thoughtful", "bouncy", "sleepy", "social", "off"] as const;
export type Manner = (typeof manners)[number];

const overrides = new Map<string, Manner>();
const key = (id: string) => "moldy.office.manner." + id;

export function mannerFor(id: string): Manner {
  const saved = overrides.get(id);
  if (saved) return saved;
  try {
    const stored = localStorage.getItem(key(id));
    const choice = manners.find((value) => value === stored);
    if (choice) {
      overrides.set(id, choice);
      return choice;
    }
  } catch {
    // The viewer also runs in storage-restricted frames.
  }
  let hash = 0;
  for (const letter of id) hash = (Math.imul(hash, 31) + letter.charCodeAt(0)) >>> 0;
  // Only an explicit preference disables gestures.
  const manner = manners[hash % (manners.length - 1)];
  overrides.set(id, manner);
  return manner;
}

export function saveManner(id: string, manner: Manner) {
  overrides.set(id, manner);
  try {
    localStorage.setItem(key(id), manner);
  } catch {
    // In private contexts the selection lasts for this session.
  }
}
