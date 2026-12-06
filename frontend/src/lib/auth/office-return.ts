const pendingKey = 'moldy.office.oidc-return'
const uuid = '[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
const officeRoute = new RegExp('^/office(?:/rooms(?:/' + uuid + ')?|/studio)?/?$', 'i')

/** Only the separate Office app needs a full document navigation after authentication. */
export function officeReturnPath(value: string | null): string | null {
  if (!value || !value.startsWith('/office/') || value.includes('\\') || /[\r\n\t]/.test(value))
    return null
  const origin = 'https://internal.invalid'
  const parsed = new URL(value, origin)
  if (
    parsed.origin !== origin ||
    !officeRoute.test(parsed.pathname) ||
    parsed.pathname !== value.split(/[?#]/, 1)[0]
  )
    return null
  return parsed.pathname + parsed.search + parsed.hash
}

export function rememberOfficeReturn(value: string | null) {
  const target = officeReturnPath(value)
  try {
    if (target) window.sessionStorage.setItem(pendingKey, target)
    else window.sessionStorage.removeItem(pendingKey)
  } catch {
    // Browsers with storage disabled can still complete their ordinary login.
  }
}

export function takeOfficeReturn(): string | null {
  try {
    const value = window.sessionStorage.getItem(pendingKey)
    window.sessionStorage.removeItem(pendingKey)
    return officeReturnPath(value)
  } catch {
    return null
  }
}

export function finishOfficeLogin(): boolean {
  const params = new URLSearchParams(window.location.search)
  const target = officeReturnPath(params.get('callbackUrl'))
  if (!target) return false
  rememberOfficeReturn(null)
  window.location.replace(target)
  return true
}
