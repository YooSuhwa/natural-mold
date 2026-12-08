
const ORG_INDEPENDENT_PATH_PREFIXES = ['/api/auth/', '/api/me/organizations', '/api/me/active-org']

export interface OrgScopeToken {
  readonly generation: number
}

let generation = 0
let controller = new AbortController()
let switching = false

export function isOrgIndependentRequestPath(path: string): boolean {
  const pathname = toPathname(path)
  return ORG_INDEPENDENT_PATH_PREFIXES.some(
    (prefix) => pathname === prefix || pathname.startsWith(prefix),
  )
}

export function currentOrgScope(): OrgScopeToken {
  return { generation }
}

export function isOrgScopeCurrent(token: OrgScopeToken): boolean {
  return !switching && token.generation === generation
}

export function beginOrgSwitch(): void {
  switching = true
  controller.abort(orgChangedReason())
}

export function finishOrgSwitch(): void {
  generation += 1
  controller = new AbortController()
  switching = false
}

/**
 * Signal for a request issued under `token`: the caller's signal combined with
 * the generation's signal, or an already-aborted signal when the token is
 * stale or a switch is in progress. Org-independent paths get the caller's
 * signal unchanged.
 */
export function signalForOrgScope(
  token: OrgScopeToken,
  path: string,
  signal?: AbortSignal | null,
): AbortSignal | undefined {
  if (isOrgIndependentRequestPath(path)) return signal ?? undefined
  if (!isOrgScopeCurrent(token)) return AbortSignal.abort(orgChangedReason())
  const orgSignal = controller.signal
  if (!signal) return orgSignal
  return anySignal([signal, orgSignal])
}

export function withOrgScopeSignal(
  path: string,
  signal?: AbortSignal | null,
): AbortSignal | undefined {
  return signalForOrgScope(currentOrgScope(), path, signal)
}

function orgChangedReason(): DOMException {
  return new DOMException('Active organization changed', 'AbortError')
}

export function anySignal(
  signals: readonly AbortSignal[],
  native: boolean = typeof AbortSignal.any === 'function',
): AbortSignal {
  if (native) return AbortSignal.any([...signals])
  const combined = new AbortController()
  const detachers: (() => void)[] = []
  const settle = (reason: unknown) => {
    for (const detach of detachers) detach()
    detachers.length = 0
    combined.abort(reason)
  }
  for (const signal of signals) {
    if (signal.aborted) {
      settle(signal.reason)
      break
    }
    const onAbort = () => settle(signal.reason)
    signal.addEventListener('abort', onAbort, { once: true })
    detachers.push(() => signal.removeEventListener('abort', onAbort))
  }
  return combined.signal
}

function toPathname(path: string): string {
  try {
    return new URL(path, 'http://org-scope.local').pathname
  } catch {
    return path
  }
}
