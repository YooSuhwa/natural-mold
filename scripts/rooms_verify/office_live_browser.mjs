import assert from 'node:assert/strict'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { chromium } from './office_live_session.mjs'

const [fixtureFile, selected] = process.argv.slice(2)
const state = JSON.parse(await readFile(fixtureFile, 'utf8'))
const output = state.output
await mkdir(output, { recursive: true })
const origin = new URL(state.app_url).origin
function fixture(name) {
  assert.ok(state[name], 'Office fixture is missing ' + name)
  return { ...state[name], app_url: origin, output }
}

const browser = await chromium.launch({
  channel: 'chromium',
  args: process.platform === 'darwin' ? ['--use-gl=angle', '--use-angle=metal'] : [],
})
const evidence = {}
const probes = {
  async directory() {
    const { runOfficeLiveDirectory } = await import('./office_live_directory.mjs')
    return runOfficeLiveDirectory(browser, { home: fixture('home'), lifecycle: fixture('lifecycle') }, output)
  },
  async touch() {
    const { runOfficeTouch } = await import('./office_live_accessibility.mjs')
    return runOfficeTouch(browser, fixture('journey'), output)
  },
  async noWebGL() {
    const { runOfficeNoWebGL } = await import('./office_live_accessibility.mjs')
    return runOfficeNoWebGL(fixture('journey'), output)
  },
  async back() {
    const { runOfficeBack } = await import('./office_live_accessibility.mjs')
    return runOfficeBack(fixture('journey'))
  },
  async roles() {
    const { runOfficeLiveRoles } = await import('./office_live_roles.mjs')
    return runOfficeLiveRoles(browser, fixture('journey'), output)
  },
  async seats() {
    const { runSeats } = await import('./office_live_seats.mjs')
    return runSeats(browser, fixture('seats'))
  },
  async staff() {
    const { runOfficeLiveStaff } = await import('./office_live_staff.mjs')
    return runOfficeLiveStaff(browser, fixture('staff'), output)
  },
  async recovery() {
    const { runOfficeRecovery } = await import('./office_live_recovery.mjs')
    return runOfficeRecovery(browser, {
      sessions: fixture('sessions'), switches: fixture('switches'), revocation: fixture('revocation'),
    }, state.options)
  },
  async performance() {
    const { runOfficeLivePerformance } = await import('./office_live_perf.mjs')
    return runOfficeLivePerformance(browser, fixture('perf'), output)
  },
}

try {
  const cases = selected ? [selected] : Object.keys(probes)
  const failures = []
  for (const name of cases) {
    assert.ok(Object.hasOwn(probes, name), 'Unknown office verification: ' + name)
    try {
      const result = await probes[name]()
      assert.ok(result, 'Missing office verification result: ' + name)
      evidence[name] = result
      await writeFile(path.join(output, 'office-live-' + name + '.json'), JSON.stringify(result, null, 2))
    } catch (error) {
      console.error('Office verification failed in', name, error)
      failures.push(new Error('Office verification failed in ' + name, { cause: error }))
    }
  }
  if (failures.length) throw new AggregateError(failures, 'Office verification failed')
  if (!selected) {
    await writeFile(path.join(output, 'office-live.json'), JSON.stringify(evidence, null, 2))
  }
} finally {
  await browser.close()
}
