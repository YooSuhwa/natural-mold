export function readLocalFlag(key: string): boolean {
  try {
    return window.localStorage.getItem(key) === '1'
  } catch {
    return false
  }
}

export function writeLocalFlag(key: string): void {
  try {
    window.localStorage.setItem(key, '1')
  } catch {}
}
