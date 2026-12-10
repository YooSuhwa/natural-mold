const PUBLIC_AUTH_PAGES = new Set(['/login', '/register', '/forgot-password', '/reset-password'])

export function isPublicAuthPage(pathname: string): boolean {
  return PUBLIC_AUTH_PAGES.has(pathname)
}
