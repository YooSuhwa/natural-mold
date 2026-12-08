
const COOKIE_NAME = 'moldy_csrf'

let inMemoryToken: string | null = null

function readCookie(name: string): string | null {
  const cookies = document.cookie ? document.cookie.split('; ') : []
  for (const part of cookies) {
    const eq = part.indexOf('=')
    if (eq === -1) continue
    if (part.slice(0, eq) === name) {
      return decodeURIComponent(part.slice(eq + 1))
    }
  }
  return null
}

export const csrfStore = {
  set(token: string) {
    inMemoryToken = token
  },
  clear() {
    inMemoryToken = null
  },
  get(): string | null {
    if (inMemoryToken) return inMemoryToken
    if (typeof document === 'undefined') return null
    const cookie = readCookie(COOKIE_NAME)
    if (cookie) inMemoryToken = cookie
    return cookie
  },
}
