import { describe, expect, it } from 'vitest'
import { gatewayModelBackendEnvironment, INDEPENDENT_JOB_SPEC } from './e2e-lane-runtime.mjs'

describe('gateway model fixtures', () => {
  const routes = 'e2e/gateway-models-routes.spec.ts'
  const usage = 'e2e/gateway-usage.spec.ts'
  const lease = 'e2e/gateway-models-lease-write.spec.ts'
  const environment = (...args) => gatewayModelBackendEnvironment('scripted-full', args)

  it('allows only loopback for the explicitly selected gateway servers', () => {
    const local = {
      CREDENTIAL_HTTP_ALLOWED_HOSTS: '127.0.0.1',
      OUTBOUND_PRIVATE_ALLOWED_HOSTS: '127.0.0.1',
    }
    expect(environment(routes)).toEqual(local)
    expect(environment(lease)).toEqual(local)
    expect(environment('--workers=1', routes, usage)).toEqual(local)
  })

  it('keeps ordinary suites and similar names on the default network policy', () => {
    expect(environment()).toBeUndefined()
    expect(environment(INDEPENDENT_JOB_SPEC)).toBeUndefined()
    expect(environment('e2e/gateway-models-other.spec.ts')).toBeUndefined()
    expect(environment('e2e/other/gateway-models-routes.spec.ts')).toBeUndefined()
    expect(environment('e2e/other/gateway-models-lease-write.spec.ts')).toBeUndefined()
  })

  it('refuses mixed and non-scripted selections', () => {
    expect(() => environment(routes, 'e2e/smoke.spec.ts')).toThrow('separately')
    expect(() => environment(lease, 'e2e/smoke.spec.ts')).toThrow('separately')
    expect(() => environment(INDEPENDENT_JOB_SPEC, usage)).toThrow('separately')
    for (const project of ['scripted-smoke', 'scripted-capture', 'live-manual']) {
      expect(() => gatewayModelBackendEnvironment(project, [routes])).toThrow('scripted-full')
      expect(() => gatewayModelBackendEnvironment(project, [lease])).toThrow('scripted-full')
    }
  })
})
