import { NextResponse, type NextRequest } from 'next/server'

const REFRESH_COOKIE = 'moldy_rt'
const PUBLIC_ROUTES = new Set<string>([
  '/login',
  '/register',
  '/forgot-password',
  '/reset-password',
])
const PUBLIC_PREFIXES = ['/shared/', '/invite/', '/moldy-login-renderer/'] as const
const SETTINGS_ALIASES = new Map([
  ['/models', '/settings/models'],
  ['/usage', '/settings/usage'],
])

function isPublic(pathname: string): boolean {
  if (PUBLIC_ROUTES.has(pathname)) return true
  return PUBLIC_PREFIXES.some((p) => pathname.startsWith(p))
}

export function proxy(request: NextRequest) {
  const { pathname, search } = request.nextUrl
  const hasRefresh = Boolean(request.cookies.get(REFRESH_COOKIE))

  if (!isPublic(pathname) && !hasRefresh) {
    const url = request.nextUrl.clone()
    url.pathname = '/login'
    url.search = ''
    url.searchParams.set('callbackUrl', pathname + (search || ''))
    return NextResponse.redirect(url)
  }

  const settingsPath = SETTINGS_ALIASES.get(pathname)
  if (settingsPath) {
    const url = request.nextUrl.clone()
    url.pathname = settingsPath
    return NextResponse.redirect(url)
  }

  return NextResponse.next()
}

export const config = {
  matcher: [
    '/((?!api|_next/static|_next/image|favicon.ico|fonts|.*\\.(?:svg|png|jpg|jpeg|webp|ico)).*)',
  ],
}
