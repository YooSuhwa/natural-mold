import { spawnSync } from 'node:child_process'
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  realpathSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { describe, expect, it, vi } from 'vitest'

import {
  buildLaneEnvironment,
  getE2ERunPaths,
  LIVE_E2E_SPECS,
  sanitizePlaywrightEnvironment,
} from './e2e-lane-contract.mjs'
import { upstreamPort } from './e2e-proxy-handler.mjs'

const frontendRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const RUNTIME_POLICY_CAPTURE_FILES = Object.freeze([
  'agent-settings.spec.ts',
  'runtime-todo-policy.spec.ts',
  'runtime-filesystem-policy.spec.ts',
  'chat-compaction.spec.ts',
  'chat-mcp-apps.spec.ts',
  'chat-commands-context.spec.ts',
  'chat-message-queue.spec.ts',
  'chat-run-summary.spec.ts',
  'chat-recovery-discovery.spec.ts',
])
const RESOURCE_CAPTURE_FILES = Object.freeze([
  'chat-side-chat.spec.ts',
  'profile-personalization.spec.ts',
  'agent-mcp-attachment.spec.ts',
  'marketplace-publish-moderation.spec.ts',
])

function collectListedNodes(report) {
  const nodes = []
  function visit(suites) {
    for (const suite of suites ?? []) {
      for (const spec of suite.specs ?? []) {
        for (const test of spec.tests ?? []) {
          nodes.push({
            file: String(spec.file),
            project: String(test.projectName),
            title: String(spec.title),
          })
        }
      }
      visit(suite.suites)
    }
  }
  visit(report.suites)
  return nodes
}

function listProject(lane, project, arguments_ = [], additionalEnvironment = {}) {
  const result = spawnSync(
    'bun',
    [
      'run',
      'playwright',
      'test',
      '--list',
      '--reporter=json',
      `--project=${project}`,
      '--workers=1',
      '--retries=0',
      ...arguments_,
    ],
    {
      cwd: frontendRoot,
      env: {
        ...process.env,
        ...additionalEnvironment,
        E2E_LANE: lane,
        E2E_PROJECT: project,
        E2E_SELECTION_ONLY: '1',
      },
      encoding: 'utf8',
    },
  )
  return result
}

function preparedRoot() {
  const runRoot = mkdtempSync(path.join(frontendRoot, 'moldy-consumer-path-probe-'))
  for (const relative of [
    'frontend/auth/scripted-full',
    'frontend/.next/scripted-full',
    'frontend/test-results/scripted-full',
    'frontend/playwright-artifacts/scripted-full',
  ]) {
    mkdirSync(path.join(runRoot, relative), { recursive: true })
  }
  return runRoot
}

describe('prepared E2E lane boundary', () => {
  it('routes only exact API namespaces to the backend', () => {
    vi.stubEnv('E2E_FRONTEND_PORT', '34000')
    vi.stubEnv('E2E_BACKEND_PORT', '34001')
    try {
      for (const prefix of ['/api', '/auth/callback', '/.well-known', '/v1', '/hooks']) {
        expect(upstreamPort(prefix)).toBe(34001)
        expect(upstreamPort(prefix + '?test=1')).toBe(34001)
        expect(upstreamPort(prefix + '/child')).toBe(34001)
        expect(upstreamPort(prefix + '-page')).toBe(34000)
      }
      expect(upstreamPort('/_next/webpack-hmr')).toBe(34000)
    } finally {
      vi.unstubAllEnvs()
    }
  })

  it('keeps the live model egress proxy separate from the Portless app', () => {
    const root = preparedRoot()
    for (const name of ['auth', '.next', 'test-results']) {
      mkdirSync(path.join(root, 'frontend', name, 'live-manual'))
    }
    const origin = 'https://e2e-0123456789abcdef01234567.moldy.localhost:33001'
    const input = {
      MOLDY_TEST_RUN_ROOT: root,
      E2E_PORTLESS: '1',
      E2E_BASE_URL: origin,
      E2E_API_BASE_URL: origin,
      E2E_LLM_BASE_URL: 'http://127.0.0.1:32011/v1',
      E2E_LLM_MODEL: 'fixture',
      E2E_LLM_API_KEY: 'fixture',
      NODE_EXTRA_CA_CERTS: path.join(root, 'tls/ca.crt'),
    }
    try {
      const env = sanitizePlaywrightEnvironment('live', input)
      expect(env.E2E_BASE_URL).toBe(origin)
      expect(env.E2E_LLM_BASE_URL).toBe(input.E2E_LLM_BASE_URL)
      expect(() =>
        sanitizePlaywrightEnvironment('live', { ...input, E2E_LLM_BASE_URL: origin }),
      ).toThrow('local egress proxy')
    } finally {
      rmSync(root, { recursive: true, force: true })
    }
  })

  it('keeps Portless trust inside the run and rejects a split origin', () => {
    const root = preparedRoot()
    const origin = 'https://e2e-0123456789abcdef01234567.moldy.localhost:33001'
    const input = {
      MOLDY_TEST_RUN_ROOT: root,
      E2E_PORTLESS: '1',
      E2E_BASE_URL: origin,
      E2E_API_BASE_URL: origin,
      NODE_EXTRA_CA_CERTS: path.join(root, 'tls/ca.crt'),
      NODE_TLS_REJECT_UNAUTHORIZED: '0',
      COOKIE_SECURE: 'false',
    }
    try {
      const env = buildLaneEnvironment('scripted', input)
      expect(env.COOKIE_SECURE).toBe('true')
      expect(env.NODE_EXTRA_CA_CERTS).toBe(input.NODE_EXTRA_CA_CERTS)
      expect(env.NODE_TLS_REJECT_UNAUTHORIZED).toBeUndefined()
      for (const change of [
        { E2E_API_BASE_URL: 'http://localhost:8101' },
        { NODE_EXTRA_CA_CERTS: '/outside/ca.crt' },
        { E2E_API_BASE_URL: 'https://example.com', E2E_BASE_URL: 'https://example.com' },
      ]) {
        expect(() => buildLaneEnvironment('scripted', { ...input, ...change })).toThrow('Portless')
      }
    } finally {
      rmSync(root, { recursive: true, force: true })
    }
  })

  it('writes the root visual matrix only to the canonical PNG capture source', () => {
    const source = readFileSync(
      path.join(frontendRoot, 'e2e/chat-langgraph-v3-visual-matrix.spec.ts'),
      'utf8',
    )
    const helpersSource = readFileSync(
      path.join(frontendRoot, 'e2e/langgraph-v3-helpers.ts'),
      'utf8',
    )

    expect(source).toContain("const CAPTURE_DIR = path.join('..', 'output', 'captures')")
    expect(source).not.toContain('task-14-assistant-thread-viewport-manifest.json')
    expect(source).not.toContain('fs.writeFile')
    expect(source).toMatch(
      /import\s*{[^}]*\bnormalizeArtifactList\b[^}]*}\s*from\s*['"]\.\/langgraph-v3-helpers['"]/s,
    )
    expect(helpersSource).toMatch(/export\s+async\s+function\s+normalizeArtifactList\s*\(/)
  })

  it('derives auth, Next build, and results from one run root', () => {
    const runRoot = preparedRoot()
    try {
      expect(getE2ERunPaths('scripted', { MOLDY_TEST_RUN_ROOT: runRoot })).toEqual({
        authStatePath: `${realpathSync(runRoot)}/frontend/auth/scripted-full/scripted-user.json`,
        buildDir: `${realpathSync(runRoot)}/frontend/.next/scripted-full`,
        resultsDir: `${realpathSync(runRoot)}/frontend/test-results/scripted-full`,
      })
    } finally {
      rmSync(runRoot, { recursive: true, force: true })
    }
  })

  it('rejects an unprepared isolated run root', () => {
    const runRoot = mkdtempSync(path.join(frontendRoot, 'moldy-consumer-path-probe-'))
    try {
      expect(() => getE2ERunPaths('scripted', { MOLDY_TEST_RUN_ROOT: runRoot })).toThrow()
    } finally {
      rmSync(runRoot, { recursive: true, force: true })
    }
  })

  it('rejects a prepared component replaced by a non-directory', () => {
    const runRoot = preparedRoot()
    rmSync(path.join(runRoot, 'frontend/auth/scripted-full'), { recursive: true })
    writeFileSync(path.join(runRoot, 'frontend/auth/scripted-full'), 'not-a-directory')
    try {
      expect(() => getE2ERunPaths('scripted', { MOLDY_TEST_RUN_ROOT: runRoot })).toThrow()
    } finally {
      rmSync(runRoot, { recursive: true, force: true })
    }
  })

  it('returns only existing contained prepared directories', () => {
    const runRoot = preparedRoot()
    try {
      const paths = getE2ERunPaths('scripted', { MOLDY_TEST_RUN_ROOT: runRoot })

      expect(path.dirname(paths.authStatePath)).toBe(
        path.join(runRoot, 'frontend/auth/scripted-full'),
      )
      expect(paths.buildDir).toBe(path.join(runRoot, 'frontend/.next/scripted-full'))
      expect(paths.resultsDir).toBe(path.join(runRoot, 'frontend/test-results/scripted-full'))
    } finally {
      rmSync(runRoot, { recursive: true, force: true })
    }
  })

  it('rejects absolute and relative paths outside the run root', () => {
    const runRoot = preparedRoot()
    try {
      expect(() =>
        getE2ERunPaths('scripted', {
          MOLDY_TEST_RUN_ROOT: runRoot,
          E2E_RESULTS_DIR: '/tmp/outside',
        }),
      ).toThrow('must remain beneath MOLDY_TEST_RUN_ROOT')
      expect(() =>
        getE2ERunPaths('scripted', { MOLDY_TEST_RUN_ROOT: runRoot, E2E_RESULTS_DIR: '../outside' }),
      ).toThrow('must remain beneath MOLDY_TEST_RUN_ROOT')
    } finally {
      rmSync(runRoot, { recursive: true, force: true })
    }
  })

  it('resolves safe relative overrides from the run root', () => {
    const runRoot = preparedRoot()
    mkdirSync(path.join(runRoot, 'safe/results'), { recursive: true })
    try {
      const paths = getE2ERunPaths('scripted', {
        MOLDY_TEST_RUN_ROOT: runRoot,
        E2E_RESULTS_DIR: 'safe/results',
      })
      expect(paths.resultsDir).toBe(path.join(realpathSync(runRoot), 'safe/results'))
    } finally {
      rmSync(runRoot, { recursive: true, force: true })
    }
  })

  it('rejects a symlink escape and accepts a prepared safe descendant', () => {
    const runRoot = preparedRoot()
    const outside = mkdtempSync(path.join(frontendRoot, '.moldy-next-lane-probe-outside-'))
    try {
      symlinkSync(outside, path.join(runRoot, 'escape'), 'dir')
      mkdirSync(path.join(runRoot, 'not-created/results'), { recursive: true })
      expect(() =>
        getE2ERunPaths('scripted', {
          MOLDY_TEST_RUN_ROOT: runRoot,
          E2E_AUTH_STATE_PATH: path.join(runRoot, 'escape', 'auth.json'),
        }),
      ).toThrow('must remain beneath MOLDY_TEST_RUN_ROOT')
      expect(
        getE2ERunPaths('scripted', {
          MOLDY_TEST_RUN_ROOT: runRoot,
          E2E_RESULTS_DIR: path.join(runRoot, 'not-created', 'results'),
        }).resultsDir,
      ).toBe(path.join(realpathSync(runRoot), 'not-created', 'results'))
    } finally {
      rmSync(runRoot, { recursive: true, force: true })
      rmSync(outside, { recursive: true, force: true })
    }
  })

  it('namespaces isolated paths by project without changing local dev defaults', () => {
    const runRoot = preparedRoot()
    for (const relative of [
      'frontend/auth/scripted-capture',
      'frontend/.next/scripted-capture',
      'frontend/test-results/scripted-capture',
    ]) {
      mkdirSync(path.join(runRoot, relative), { recursive: true })
    }
    try {
      const full = getE2ERunPaths('scripted', {
        MOLDY_TEST_RUN_ROOT: runRoot,
        E2E_PROJECT: 'scripted-full',
      })
      const capture = getE2ERunPaths('scripted', {
        MOLDY_TEST_RUN_ROOT: runRoot,
        E2E_PROJECT: 'scripted-capture',
      })

      expect(full.resultsDir).not.toBe(capture.resultsDir)
      expect(getE2ERunPaths('scripted', {})).toEqual({
        authStatePath: './e2e/.auth/scripted-user.json',
        buildDir: '.next',
        resultsDir: 'test-results/scripted',
      })
    } finally {
      rmSync(runRoot, { recursive: true, force: true })
    }
  })

  it('loads a Next config whose distDir resolves to the prepared build directory', () => {
    const sourceFrontend = process.env.MOLDY_FRONTEND_SOURCE_ROOT ?? frontendRoot
    const runner = path.resolve(sourceFrontend, '../scripts/run-isolated-command.sh')
    const probe = [
      "import path from 'node:path'",
      "import {realpathSync} from 'node:fs'",
      "import configModule from 'next/dist/server/config.js'",
      "const config=await configModule.default('phase-production-build',process.cwd(),{silent:true})",
      "console.log('PROBE='+JSON.stringify({root:realpathSync(process.env.MOLDY_TEST_RUN_ROOT),distDir:config.distDir,resolved:path.join(process.cwd(),config.distDir)}))",
    ].join(';')
    const result = spawnSync(
      '/bin/bash',
      [runner, '--cwd', 'frontend', '--', process.execPath, '--input-type=module', '--eval', probe],
      { cwd: frontendRoot, env: { ...process.env, E2E_LANE: 'scripted' }, encoding: 'utf8' },
    )
    expect(result.status, result.stderr).toBe(0)
    const line = result.stdout.split('\n').find((value) => value.startsWith('PROBE='))
    expect(line).toBeDefined()
    const loaded = JSON.parse(line.slice('PROBE='.length))
    expect(path.isAbsolute(loaded.distDir)).toBe(false)
    expect(loaded.resolved).toBe(path.join(loaded.root, 'frontend', '.next', 'scripted-full'))
  }, 60_000)

  it('lists a named project without database or server lifecycle side effects', () => {
    const result = spawnSync(
      'bun',
      ['run', 'playwright', 'test', '--list', '--project=scripted-smoke'],
      {
        cwd: frontendRoot,
        env: {
          ...process.env,
          E2E_LANE: 'scripted',
          E2E_PROJECT: 'scripted-smoke',
          E2E_SELECTION_ONLY: '1',
        },
        encoding: 'utf8',
      },
    )

    expect(result.status, result.stderr).toBe(0)
    expect(result.stdout).toContain('[scripted-smoke]')
  }, 60_000)

  it('keeps the prepared artifact parent when Playwright clears its disposable output child', () => {
    const runRoot = preparedRoot()
    const artifactRoot = path.join(runRoot, 'frontend/playwright-artifacts')
    const outputChild = path.join(artifactRoot, 'scripted-full')
    mkdirSync(outputChild, { recursive: true })
    try {
      const result = listProject('scripted', 'scripted-full', [], {
        MOLDY_TEST_RUN_ROOT: runRoot,
        MOLDY_BACKEND_SOURCE_ROOT: path.resolve(frontendRoot, '../backend'),
      })

      expect(result.status, result.stderr).toBe(0)
      expect(existsSync(artifactRoot)).toBe(true)
    } finally {
      rmSync(runRoot, { recursive: true, force: true })
    }
  }, 60_000)

  it('selects all and only the four configured projects with their exact topology', () => {
    const selections = new Map(
      [
        ['scripted', 'scripted-smoke'],
        ['scripted', 'scripted-full'],
        ['scripted', 'scripted-capture'],
        ['live', 'live-manual'],
      ].map(([lane, project]) => {
        const result = listProject(lane, project)
        expect(result.status, result.stderr).toBe(0)
        return [project, collectListedNodes(JSON.parse(result.stdout))]
      }),
    )

    const smoke = selections.get('scripted-smoke')
    const full = selections.get('scripted-full')
    const capture = selections.get('scripted-capture')
    const live = selections.get('live-manual')

    for (const [project, nodes] of selections) {
      expect(nodes).toBeDefined()
      expect(new Set(nodes.map((node) => node.project))).toEqual(new Set([project]))
    }
    expect(new Set(smoke.map((node) => node.file))).toEqual(
      new Set(['smoke.spec.ts', 'ag-ui-reconnect.spec.ts', 'account-mail.spec.ts']),
    )
    expect(full.some((node) => /(^|\/)(captures|manual)/.test(node.file))).toBe(false)
    expect(full.every((node) => !LIVE_E2E_SPECS.includes(`e2e/${node.file}`))).toBe(true)
    const fullFiles = new Set(full.map((node) => node.file))
    const captureFiles = new Set(capture.map((node) => node.file))
    for (const file of [...RUNTIME_POLICY_CAPTURE_FILES, ...RESOURCE_CAPTURE_FILES]) {
      expect(captureFiles.has(file)).toBe(true)
      expect(fullFiles.has(file)).toBe(true)
    }
    expect(captureFiles.has('chat-langgraph-v3-visual-matrix.spec.ts')).toBe(true)
    expect(capture.some((node) => node.file.startsWith('captures/'))).toBe(true)
    expect(
      capture.every(
        (node) =>
          node.file.startsWith('captures/') ||
          node.file === 'chat-dictation.spec.ts' ||
          node.file === 'chat-langgraph-v3-visual-matrix.spec.ts' ||
          RUNTIME_POLICY_CAPTURE_FILES.includes(node.file) ||
          RESOURCE_CAPTURE_FILES.includes(node.file),
      ),
    ).toBe(true)
    const visualMatrixNodes = capture.filter(
      (node) => node.file === 'chat-langgraph-v3-visual-matrix.spec.ts',
    )
    expect(visualMatrixNodes).toEqual([
      {
        file: 'chat-langgraph-v3-visual-matrix.spec.ts',
        project: 'scripted-capture',
        title: 'captures planning, subagent, and HITL pending states',
      },
      {
        file: 'chat-langgraph-v3-visual-matrix.spec.ts',
        project: 'scripted-capture',
        title: 'captures completed HITL, artifacts, share, and mobile states',
      },
      {
        file: 'chat-langgraph-v3-visual-matrix.spec.ts',
        project: 'scripted-capture',
        title: 'captures active streaming and completed stream states',
      },
    ])
    expect(captureFiles.has('skill-studio.spec.ts')).toBe(false)
    expect(live).toEqual([
      {
        file: 'agent-live-quality.spec.ts',
        project: 'live-manual',
        title: 'follows a bounded instruction through a live model chat',
      },
      {
        file: 'agent-triggers.spec.ts',
        project: 'live-manual',
        title: 'a created interval trigger renders in the settings triggers tab',
      },
      {
        file: 'builder.spec.ts',
        project: 'live-manual',
        title: 'starts a session and runs the build pipeline from an initial message',
      },
      {
        file: 'operator-screens.spec.ts',
        project: 'live-manual',
        title: 'System LLM shows the seed-configured role slots',
      },
      {
        file: 'operator-screens.spec.ts',
        project: 'live-manual',
        title: 'creates and deletes a system credential through the catalog modal',
      },
      { file: 'team-messaging-live.spec.ts', project: 'live-manual', title: 'L01 · 메인에게 범위 확인' },
      { file: 'team-messaging-live.spec.ts', project: 'live-manual', title: 'L02 · 형제에게 직접 질문' },
      { file: 'team-messaging-live.spec.ts', project: 'live-manual', title: 'L03 · 같은 이름의 두 작업' },
      { file: 'team-messaging-live.spec.ts', project: 'live-manual', title: 'L04 · 사용자 판단과 재개' },
      { file: 'team-messaging-live.spec.ts', project: 'live-manual', title: 'L05 · 중지와 늦은 회신' },
      { file: 'team-messaging-live.spec.ts', project: 'live-manual', title: 'L06 · 도구를 지정하지 않은 협업' },
    ])
  }, 60_000)

  it('stops a run at the limit that the runner sets in CI', () => {
    const result = listProject('scripted', 'scripted-full', ['e2e/smoke.spec.ts'], {
      E2E_TIME_LIMIT_MINUTES: '30',
    })

    expect(result.status, result.stderr).toBe(0)
    expect(JSON.parse(result.stdout).config.globalTimeout).toBe(1_800_000)
  }, 60_000)

  it('rejects unknown, cross-lane, and concurrency-changing CLI selections before resources start', () => {
    const invalidProject = listProject('scripted', 'scripted-unlisted')
    const crossLaneProject = listProject('scripted', 'live-manual')
    const workerOverride = listProject('scripted', 'scripted-smoke', ['--workers=2'])
    const retryOverride = listProject('scripted', 'scripted-smoke', ['--retries=1'])

    expect(invalidProject.status).not.toBe(0)
    expect(crossLaneProject.status).not.toBe(0)
    expect(workerOverride.status).not.toBe(0)
    expect(retryOverride.status).not.toBe(0)
    expect(workerOverride.stderr).toContain('--workers=1')
    expect(retryOverride.stderr).toContain('--retries=0')
  }, 60_000)

  it('allows canonical scripted smoke narrowing but rejects traversal and live narrowing', () => {
    const smoke = listProject('scripted', 'scripted-smoke', ['e2e/smoke.spec.ts'])
    const traversal = listProject('scripted', 'scripted-smoke', ['e2e/../smoke.spec.ts'])
    const liveNarrowing = listProject('live', 'live-manual', ['e2e/builder.spec.ts'])

    expect(smoke.status, smoke.stderr).toBe(0)
    const smokeNodes = collectListedNodes(JSON.parse(smoke.stdout))
    expect(smokeNodes.length).toBeGreaterThan(0)
    expect(smokeNodes.every((node) => node.file === 'smoke.spec.ts')).toBe(true)
    expect(traversal.status).not.toBe(0)
    expect(liveNarrowing.status).not.toBe(0)
    expect(traversal.stderr).toContain('normalized scripted spec selection')
    expect(liveNarrowing.stderr).toContain('does not allow direct spec or title selection')
  }, 60_000)
})
