import {
  chmodSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  realpathSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from 'node:fs'
import { spawnSync } from 'node:child_process'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { describe, expect, it, vi } from 'vitest'

import {
  assertIsolatedDatabaseEnvironment,
  assertE2ELaneNodeVersion,
  buildBackendWebServerCommand,
  buildE2ELauncherEnvironment,
  buildLaneEnvironment,
  buildFrontendWebServerCommand,
  buildJobWorkerCommand,
  buildPlaywrightProjectUse,
  buildExactLiveTitleFilter,
  E2E_PROJECTS,
  getE2EAuthStatePath,
  getE2ERunPaths,
  getLaneDefaultPorts,
  getPlaywrightExecutionPolicy,
  getPlaywrightWebServerTimeout,
  getPlaywrightArtifactsDirectory,
  JOB_WORKER_READY,
  LIVE_E2E_CASES,
  LIVE_E2E_SPECS,
  LIVE_E2E_SPEC_GLOBS,
  normalizePlaywrightArguments,
  resolveE2EProject,
  resolveConfiguredE2EProject,
  sanitizePlaywrightEnvironment,
  validatePlaywrightCliArguments,
} from './e2e-lane-contract.mjs'
import {
  INDEPENDENT_JOB_SPEC,
  attachmentSearchEnvironment,
  independentJobBackendEnvironment,
} from './e2e-lane-runtime.mjs'
import {
  authenticationSetupFailure,
  resolveSkillNodeModulesDirectory,
} from '../e2e/global-setup.mjs'
import {
  collectJsonNodes,
  parseArguments,
  runIsolatedLane,
  runResourceFreeLiveList,
} from './run-e2e-lane.mjs'

const frontendRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')

describe('E2E lane contract', () => {
  it('preserves the runner trace opt-in across local scripted-full worker reloads only', () => {
    const optIn = { E2E_LOCAL_TRACE: '1' }
    const sanitize = (env) => sanitizePlaywrightEnvironment('scripted', env, 'scripted-full')
    expect(sanitize(sanitize(optIn)).E2E_LOCAL_TRACE).toBe('1')
    for (const env of [{}, { ...optIn, CI: '1' }, { ...optIn, E2E_SELECTION_ONLY: '1' }]) {
      expect(sanitize(env).E2E_LOCAL_TRACE).toBeUndefined()
    }
    for (const project of ['scripted-smoke', 'scripted-capture', 'scripted-protected-webkit']) {
      const env = project === 'scripted-protected-webkit' ? { ...optIn, E2E_PROTECTED_HTTPS: '1' } : optIn
      expect(sanitizePlaywrightEnvironment('scripted', env, project).E2E_LOCAL_TRACE).toBeUndefined()
    }
    const live = { ...optIn, E2E_SELECTION_ONLY: '1' }
    expect(sanitizePlaywrightEnvironment('live', live, 'live-manual').E2E_LOCAL_TRACE).toBeUndefined()
  })

  it('enables attachment search in scripted-full without leaking it to smoke or live', () => {
    const full = sanitizePlaywrightEnvironment('scripted', {}, 'scripted-full')
    expect(full.DOCUMENT_READ_V2).toBe('true')
    const inherited = { DOCUMENT_READ_V2: 'true', E2E_SELECTION_ONLY: '1' }
    const smoke = sanitizePlaywrightEnvironment('scripted', inherited, 'scripted-smoke')
    const live = sanitizePlaywrightEnvironment('live', inherited, 'live-manual')
    expect(smoke.DOCUMENT_READ_V2).toBeUndefined()
    expect(live.DOCUMENT_READ_V2).toBeUndefined()
  })

  it('permits only the standalone live list operation', () => {
    expect(parseArguments('live', ['--list']).forwarded).toEqual(['--list'])
    expect(() => parseArguments('live', ['--list', 'e2e/foo.spec.ts'])).toThrow()
    expect(() => parseArguments('scripted', ['--list'])).toThrow()
  })

  it('collects the AG-UI approval readiness and side chat cases', () => {
      const approval = 'ag-ui-approval-readiness.spec.ts'
      const shared = 'chat-side-chat.spec.ts'
      const list = spawnSync(
        process.execPath,
        [
          'node_modules/@playwright/test/cli.js',
          'test',
          '--list',
          '--reporter=json',
          '--project=scripted-full',
          `e2e/${approval}`,
          `e2e/${shared}`,
        ],
        {
          cwd: frontendRoot,
          env: {
            PATH: process.env.PATH,
            HOME: process.env.HOME,
            E2E_SELECTION_ONLY: '1',
          },
          encoding: 'utf8',
          timeout: 20_000,
        },
      )
      expect(list.status, list.stderr).toBe(0)
      const files = JSON.parse(list.stdout).suites.map((suite) => path.basename(suite.file))
      expect(files.sort()).toEqual([approval, shared])
  }, 25_000)

  it('enables pinned file search in the full suite and its explicit selections only', () => {
    const spec = 'e2e/chat-attachments-display.spec.ts'
    const other = 'e2e/auth.spec.ts'
    for (const args of [[], [spec], [other, spec]]) {
      expect(attachmentSearchEnvironment('scripted-full', args)).toEqual({ DOCUMENT_READ_V2: 'true' })
    }
    expect(attachmentSearchEnvironment('scripted-full', [other])).toBeUndefined()
    expect(attachmentSearchEnvironment('scripted-smoke', [])).toBeUndefined()
    expect(attachmentSearchEnvironment('live-manual', [])).toBeUndefined()
  })

  it('grants loopback to the independent model fixture only in its dedicated scripted selection', () => {
    const spec = INDEPENDENT_JOB_SPEC
    expect(independentJobBackendEnvironment('scripted-full', [spec])).toEqual({
      E2E_INDEPENDENT_JOBS_ENABLED: 'true',
      INDEPENDENT_CHAT_JOBS_ENABLED: 'true',
      CHAT_WORK_NOTIFICATIONS_ENABLED: 'true',
      CREDENTIAL_HTTP_ALLOWED_HOSTS: '127.0.0.1',
      OUTBOUND_PRIVATE_ALLOWED_HOSTS: '127.0.0.1',
    })
    expect(independentJobBackendEnvironment('scripted-full', [])).toBeUndefined()
    expect(independentJobBackendEnvironment('scripted-full', ['e2e/smoke.spec.ts'])).toBeUndefined()
    expect(() => independentJobBackendEnvironment('live-manual', [spec])).toThrow('scripted-full')
    expect(() =>
      independentJobBackendEnvironment('scripted-full', [spec, 'e2e/smoke.spec.ts']),
    ).toThrow('alone')
  })

  it('consumes only the redundant fixed worker and retry options', () => {
    expect(
      parseArguments('scripted', [
        '--project=scripted-full',
        'e2e/smoke.spec.ts',
        '--workers=1',
        '--retries=0',
      ]),
    ).toEqual({ project: 'scripted-full', forwarded: ['e2e/smoke.spec.ts'] })
    expect(() => parseArguments('scripted', ['--workers=2'])).toThrow(
      'Only --workers=1 and --retries=0',
    )
    expect(() => parseArguments('scripted', ['--retries=1'])).toThrow(
      'Only --workers=1 and --retries=0',
    )
    expect(() => parseArguments('scripted', ['--workers', '1'])).toThrow(
      'Only --workers=1 and --retries=0',
    )
  })
  it('fails before lane startup unless the launcher uses Node 26.15.1', () => {

    expect(() => assertE2ELaneNodeVersion('v26.15.1')).not.toThrow()
    for (const version of ['v26.15.0', 'not-a-version']) {
      const start = () => assertE2ELaneNodeVersion(version)
      expect(start).toThrow(`지금 버전은 ${version}입니다`)
      expect(start).toThrow('nvm install 26.15.1')
      expect(start).toThrow('PATH="$HOME/.nvm/versions/node/v26.15.1/bin:$PATH"')
    }
  })

  it('enables chat goal delivery only in the opted-in scripted organization', () => {
    const optIn = { E2E_CHAT_GOAL_NOTIFICATIONS: '1' }
    const env = buildLaneEnvironment('scripted', optIn, 'scripted-full')
    expect(env.CONVERSATION_GOAL_ORG_IDS).toBe('["a79a6b5b-9a26-5e0a-8d6c-c9977f83f592"]')
    expect(env.CHAT_WORK_NOTIFICATIONS_ENABLED).toBe('true')
    expect(
      buildLaneEnvironment('scripted', {
        CONVERSATION_GOAL_ORG_IDS: '[]',
        CHAT_WORK_NOTIFICATIONS_ENABLED: 'true',
      }).CHAT_WORK_NOTIFICATIONS_ENABLED,
    ).toBeUndefined()
    expect(() => buildLaneEnvironment('scripted', optIn, 'scripted-smoke')).toThrow('scripted-full')
  })

  it('builds and starts the frontend with its API URL and the default AG-UI client', () => {
    const command = buildFrontendWebServerCommand('http://localhost:8101', '3100')
    expect(command).toContain('bun run prepare:assets')
    expect(command).not.toContain('NEXT_PUBLIC_CHAT_RUNTIME')
    expect(command.split('NEXT_PUBLIC_API_BASE_URL=http://localhost:8101')).toHaveLength(3)
    expect(command).toContain('bun run next build --webpack')
    expect(command).toContain('bun run next start --port 3100')
    expect(command).not.toContain('next dev')
  })

  it('enables only the isolated HTTPS projects and keeps ordinary lanes unchanged', () => {
    const input = { E2E_PROTECTED_HTTPS: '1', COOKIE_SECURE: 'true', NODE_EXTRA_CA_CERTS: '/run/tls/ca.crt' }
    expect(buildLaneEnvironment('scripted',input,'scripted-protected-webkit')).toMatchObject(input)
    expect(buildPlaywrightProjectUse('scripted-protected-webkit')).toEqual({browserName:'webkit', trace:'off', screenshot:'off'})
    expect(() => buildLaneEnvironment('scripted',input,'scripted-smoke')).toThrow('HTTPS')
    expect(() => buildLaneEnvironment('scripted',{},'scripted-protected-webkit')).toThrow('HTTPS')
    expect(buildLaneEnvironment('scripted',{COOKIE_SECURE:'true'},'scripted-full')).not.toHaveProperty('COOKIE_SECURE')
  })

  it('keeps each project artifact policy compatible with export rules', () => {
    const smokeUse = buildPlaywrightProjectUse('scripted-smoke')
    const fullUse = buildPlaywrightProjectUse('scripted-full')
    const captureUse = buildPlaywrightProjectUse('scripted-capture')
    const liveUse = buildPlaywrightProjectUse('live-manual')

    expect(smokeUse).toEqual({ browserName: 'chromium', trace: 'off', screenshot: 'off' })
    expect(fullUse).toEqual({ browserName: 'chromium', trace: 'off', screenshot: 'off' })
    expect(captureUse).toEqual({ browserName: 'chromium' })
    expect(liveUse).toEqual({ browserName: 'chromium', trace: 'off', screenshot: 'off' })
    expect(getPlaywrightExecutionPolicy()).toEqual({ workers: 1, retries: 0 })
  })

  it('gives production web servers enough time to build on a cold CI runner', () => {
    const config = readFileSync(path.join(frontendRoot, 'playwright.config.mts'), 'utf8')

    expect(getPlaywrightWebServerTimeout()).toBe(300_000)
    expect(config).toContain('const webServerTimeout = getPlaywrightWebServerTimeout()')
    expect(config.match(/timeout: webServerTimeout/g)).toHaveLength(4)
  })

  it('validates CLI project selection only in the coordinator and trusts the worker project', () => {
    const environment = { E2E_PROJECT: 'scripted-smoke', E2E_SELECTION_ONLY: '1' }

    expect(() => resolveConfiguredE2EProject('scripted', environment, ['test', '--list'])).toThrow(
      'requires --project=scripted-smoke',
    )
    expect(() =>
      resolveConfiguredE2EProject('scripted', environment, [
        'test',
        '--project=scripted-full',
        '--list',
      ]),
    ).toThrow('requires --project=scripted-smoke')

    expect(
      resolveConfiguredE2EProject('scripted', { ...environment, TEST_WORKER_INDEX: '0' }, ['test']),
    ).toBe('scripted-smoke')
    expect(() =>
      resolveConfiguredE2EProject(
        'scripted',
        { E2E_PROJECT: 'live-manual', TEST_WORKER_INDEX: '0' },
        ['test'],
      ),
    ).toThrow('not valid for the scripted lane')
  })

  it('uses the validated backend source for isolated skill-node dependencies', () => {
    const runRoot = '/tmp/moldy-prepared-run'
    const backendSourceRoot = '/tmp/moldy-backend-source'

    const directory = resolveSkillNodeModulesDirectory({
      MOLDY_TEST_RUN_ROOT: runRoot,
      MOLDY_BACKEND_SOURCE_ROOT: backendSourceRoot,
    })

    expect(directory).toBe('/tmp/moldy-backend-source/skill-node/node_modules')
    expect(directory).not.toContain('/tmp/moldy-prepared-run/backend')
  })

  it('rejects missing and relative backend sources only for isolated setup', () => {
    const isolated = { MOLDY_TEST_RUN_ROOT: '/tmp/moldy-prepared-run' }

    expect(() => resolveSkillNodeModulesDirectory(isolated)).toThrow('MOLDY_BACKEND_SOURCE_ROOT')
    expect(() =>
      resolveSkillNodeModulesDirectory({
        ...isolated,
        MOLDY_BACKEND_SOURCE_ROOT: '../backend',
      }),
    ).toThrow('must be absolute')
  })

  it('preserves repo-relative skill-node lookup outside isolated setup', () => {
    const repositoryRoot = '/tmp/moldy-local-repository'

    const directory = resolveSkillNodeModulesDirectory(
      { MOLDY_BACKEND_SOURCE_ROOT: '/tmp/ignored-backend-source' },
      repositoryRoot,
    )

    expect(directory).toBe('/tmp/moldy-local-repository/backend/skill-node/node_modules')
  })

  it('keeps the isolated runner selection for local MCP fixtures only in scripted workers', () => {
    const root = mkdtempSync(path.join(os.tmpdir(), 'moldy-mcp-lane-'))
    try {
      for (const project of ['scripted-full', 'live-manual']) {
        for (const directory of ['auth', '.next', 'test-results']) {
          mkdirSync(path.join(root, 'frontend', directory, project), { recursive: true })
        }
      }
      const runner = { MOLDY_TEST_RUN_ROOT: root, MCP_GATEWAY_ENABLED: 'false' }
      const scripted = (env) => sanitizePlaywrightEnvironment('scripted', env, 'scripted-full')
      const worker = scripted(runner)
      expect(worker.MCP_GATEWAY_ENABLED).toBe('false')
      expect(scripted(worker).MCP_GATEWAY_ENABLED).toBe('false')
      expect(scripted({ MOLDY_TEST_RUN_ROOT: root }).MCP_GATEWAY_ENABLED).toBeUndefined()
      expect(scripted({ MCP_GATEWAY_ENABLED: 'false' }).MCP_GATEWAY_ENABLED).toBeUndefined()
      expect(scripted({ ...runner, MCP_GATEWAY_ENABLED: 'invalid' }).MCP_GATEWAY_ENABLED).toBeUndefined()
      const live = sanitizePlaywrightEnvironment(
        'live',
        { ...runner, E2E_SELECTION_ONLY: '1' },
        'live-manual',
      )
      expect(live.MCP_GATEWAY_ENABLED).toBeUndefined()
    } finally {
      rmSync(root, { recursive: true, force: true })
    }
  })

  it('uses the scripted model when LiteLLM variables are inherited', () => {
    const inheritedEnvironment = {
      E2E_LLM_BASE_URL: 'https://litellm.example.test/v1',
      E2E_LLM_API_KEY: 'secret-not-logged',
      E2E_LLM_MODEL: 'gpt-test',
    }

    const environment = buildLaneEnvironment('scripted', inheritedEnvironment)

    expect(environment.E2E_SCRIPTED_MODEL_ENABLED).toBe('true')
    expect(environment.E2E_LLM_BASE_URL).toBeUndefined()
    expect(environment.E2E_LLM_API_KEY).toBeUndefined()
    expect(environment.E2E_LLM_MODEL).toBeUndefined()
    expect(environment.OPENAI_API_KEY).toBeUndefined()
    expect(environment.TAVILY_API_KEY).toBeUndefined()
    expect(environment.E2E_PROJECT).toBe('scripted-full')
    expect(environment.E2E_FRONTEND_PORT).toBe('3100')
    expect(environment.E2E_BACKEND_PORT).toBe('8101')
  })

  it('runs the job worker with the backend interpreter and the lane model switch', () => {
    const scripted = buildJobWorkerCommand('scripted')
    expect(scripted).toBe(
      'E2E_SCRIPTED_MODEL_ENABLED=true "${MOLDY_GATE_PYTHON:-./.venv/bin/python}" -m app.jobs.worker',
    )
    expect(buildJobWorkerCommand('scripted', true)).toBe(
      scripted + ' --types conversation.run,conversation.run@v2,conversation.run@v3,conversation.run@v4,conversation.run@v5,conversation.room.run@v1,conversation.room.run@v2,conversation.room.run@v3,conversation.room.run@v4,conversation.room.run@v5,conversation.room.run@v6,conversation.room.run@v7,trigger.run,agent_api.run',
    )
    expect(buildJobWorkerCommand('live')).toContain('E2E_SCRIPTED_MODEL_ENABLED=false ')
    expect(() => buildJobWorkerCommand('other')).toThrow()
    expect(JOB_WORKER_READY.test("job worker host-1-ab12 started for ['workflow.run']")).toBe(true)
  })

  it('keeps scripted webServer commands free of LiteLLM names while subprocess env strips them', () => {
    const scriptedBackendCommand = buildBackendWebServerCommand(
      'scripted',
      false,
      'http://localhost:3100,http://127.0.0.1:3100',
      8101,
    )
    const inheritedEnvironment = {
      E2E_LLM_BASE_URL: 'https://litellm.example.test/v1',
      E2E_LLM_API_KEY: 'secret-not-logged',
      E2E_LLM_MODEL: 'gpt-test',
    }

    const subprocessEnvironment = buildE2ELauncherEnvironment(
      'scripted',
      'scripted-full',
      inheritedEnvironment,
    )

    expect(scriptedBackendCommand).toContain('E2E_SCRIPTED_MODEL_ENABLED=true')
    expect(scriptedBackendCommand).not.toMatch(/E2E_LLM_(BASE_URL|API_KEY|MODEL)/)
    expect(
      Object.keys(subprocessEnvironment).filter((name) => name.startsWith('E2E_LLM_')),
    ).toEqual([])
  })

  it('keeps provider and tool keys out of the scripted lifecycle launcher environment', () => {
    const inheritedEnvironment = {
      PATH: process.env.PATH ?? '',
      HOME: '/tmp/moldy-home',
      CI: 'true',
      DOCKER_HOST: 'unix:///var/run/docker.sock',
      DOCKER_CONFIG: '/tmp/attacker-docker-config',
      DOCKER_CONTEXT: 'attacker-context',
      E2E_RUN_MANIFEST: '/tmp/manifest.json',
      E2E_TEST_TIMEOUT_MS: '60000',
      GITHUB_STEP_SUMMARY: '/tmp/summary.md',
      NEXT_PUBLIC_CHAT_RUNTIME: 'langgraph_v3',
      OPENAI_API_KEY: 'provider-sentinel',
      TAVILY_API_KEY: 'tool-sentinel',
      E2E_EGRESS_UPSTREAM_API_KEY: 'proxy-sentinel',
      OTEL_EXPORTER_OTLP_HEADERS: 'telemetry-sentinel',
      NODE_OPTIONS: '--trace-warnings',
    }

    const environment = buildE2ELauncherEnvironment(
      'scripted',
      'scripted-full',
      inheritedEnvironment,
    )

    expect(environment).toMatchObject({
      PATH: inheritedEnvironment.PATH,
      HOME: inheritedEnvironment.HOME,
      CI: 'true',
      E2E_RUN_MANIFEST: inheritedEnvironment.E2E_RUN_MANIFEST,
      E2E_TEST_TIMEOUT_MS: '60000',
      GITHUB_STEP_SUMMARY: inheritedEnvironment.GITHUB_STEP_SUMMARY,
    })
    expect(environment.NEXT_PUBLIC_CHAT_RUNTIME).toBeUndefined()
    expect(environment.OPENAI_API_KEY).toBeUndefined()
    expect(environment.TAVILY_API_KEY).toBeUndefined()
    expect(environment.E2E_EGRESS_UPSTREAM_API_KEY).toBeUndefined()
    expect(environment.OTEL_EXPORTER_OTLP_HEADERS).toBeUndefined()
    expect(environment.NODE_OPTIONS).toBeUndefined()
    expect(environment.E2E_LLM_API_KEY).toBeUndefined()
    expect(environment.DOCKER_HOST).toBeUndefined()
    expect(environment.DOCKER_CONFIG).toBeUndefined()
    expect(environment.DOCKER_CONTEXT).toBeUndefined()
  })

  it('drops ambient Python controls before the fixed lifecycle derives its interpreter', () => {
    const inheritedEnvironment = {
      MOLDY_GATE_PYTHON: '/untrusted/gate-python',
      PYTHON: '/untrusted/python',
    }

    const launcherEnvironment = buildE2ELauncherEnvironment(
      'scripted',
      'scripted-full',
      inheritedEnvironment,
    )

    expect(launcherEnvironment.MOLDY_GATE_PYTHON).toBeUndefined()
    expect(launcherEnvironment.PYTHON).toBeUndefined()

    const workerEnvironment = sanitizePlaywrightEnvironment(
      'scripted',
      { ...launcherEnvironment, MOLDY_GATE_PYTHON: '/fixed/runner/python' },
      'scripted-full',
    )
    const command = buildBackendWebServerCommand(
      'scripted',
      false,
      'http://localhost:3100,http://127.0.0.1:3100',
      8101,
    )

    expect(workerEnvironment.MOLDY_GATE_PYTHON).toBe('/fixed/runner/python')
    expect(workerEnvironment.PYTHON).toBeUndefined()
    expect(command).toContain('"${MOLDY_GATE_PYTHON:-./.venv/bin/python}" -m uvicorn')
    expect(command).not.toContain('uv run')
  })

  it('quotes the runner interpreter and uses the backend-local standalone fallback', () => {
    const tempRoot = mkdtempSync(path.join(os.tmpdir(), 'moldy-python-command-'))
    const backendRoot = path.join(tempRoot, 'backend')
    const fallback = path.join(backendRoot, '.venv', 'bin', 'python')
    const injectedMarker = path.join(tempRoot, 'injected-marker')
    const capturedArguments = path.join(tempRoot, 'arguments.txt')
    const hostileName = path.join(tempRoot, 'python $(touch injected-marker)')
    const command = buildBackendWebServerCommand(
      'scripted',
      false,
      'http://localhost:3100,http://127.0.0.1:3100',
      8101,
    )
    const script = '#!/bin/sh\nprintf "%s\\n" "$@" > "$MOLDY_CAPTURE_ARGS"\n'

    try {
      mkdirSync(path.dirname(fallback), { recursive: true })
      for (const executable of [hostileName, fallback]) {
        writeFileSync(executable, script, { mode: 0o700 })
        chmodSync(executable, 0o700)
      }

      for (const gatePython of [hostileName, undefined]) {
        rmSync(capturedArguments, { force: true })
        const environment = {
          PATH: '/usr/bin:/bin',
          MOLDY_CAPTURE_ARGS: capturedArguments,
          ...(gatePython ? { MOLDY_GATE_PYTHON: gatePython } : {}),
        }
        const result = spawnSync('/bin/sh', ['-ceu', command], {
          cwd: backendRoot,
          env: environment,
          encoding: 'utf8',
        })

        expect(result.status, result.stderr).toBe(0)
        expect(readFileSync(capturedArguments, 'utf8').trim().split('\n')).toEqual([
          '-m',
          'uvicorn',
          'app.main:app',
          '--port',
          '8101',
        ])
        expect(existsSync(injectedMarker)).toBe(false)
      }
    } finally {
      rmSync(tempRoot, { recursive: true, force: true })
    }
  })

  it('passes only the live connection and its call limit to the live lifecycle launcher', () => {
    const inheritedEnvironment = {
      E2E_LLM_BASE_URL: 'https://litellm.example.test/v1',
      E2E_LLM_API_KEY: 'live-connection-key',
      E2E_LLM_MODEL: 'claude-sonnet-4-6',
      OPENAI_API_KEY: 'provider-sentinel',
    }

    const environment = buildE2ELauncherEnvironment('live', 'live-manual', inheritedEnvironment)

    expect(Object.keys(environment).filter((name) => name.startsWith('E2E_LLM_'))).toEqual([
      'E2E_LLM_BASE_URL',
      'E2E_LLM_API_KEY',
      'E2E_LLM_MODEL',
      'E2E_LLM_MAX_CALLS',
    ])
    expect(environment.OPENAI_API_KEY).toBeUndefined()
  })

  const direct = {
    E2E_LLM_BASE_URL: 'https://direct.example.test/v1',
    E2E_LLM_API_KEY: 'direct-key',
  }
  const litellm = {
    LITELLM_BASE_URL: 'https://litellm.example.test/v1',
    LITELLM_API_KEY: 'litellm-key',
  }

  it('starts the live lane from the local LiteLLM pair without passing its names on', () => {
    const environment = buildE2ELauncherEnvironment('live', 'live-manual', litellm)

    expect(environment).toEqual({
      E2E_LLM_BASE_URL: 'https://litellm.example.test/v1',
      E2E_LLM_API_KEY: 'litellm-key',
      E2E_LLM_MODEL: 'claude-sonnet-5-5',
      E2E_LLM_MAX_CALLS: '250',
    })
  })

  it('drops the blanks around the address and the key', () => {
    const environment = buildE2ELauncherEnvironment('live', 'live-manual', {
      LITELLM_BASE_URL: ` ${litellm.LITELLM_BASE_URL} `,
      LITELLM_API_KEY: `${litellm.LITELLM_API_KEY}\n`,
    })

    expect(environment).toMatchObject({
      E2E_LLM_BASE_URL: litellm.LITELLM_BASE_URL,
      E2E_LLM_API_KEY: litellm.LITELLM_API_KEY,
    })
  })

  it('keeps a directly configured connection ahead of the local LiteLLM pair', () => {
    const environment = buildE2ELauncherEnvironment('live', 'live-manual', {
      ...litellm,
      ...direct,
      E2E_LLM_MODEL: 'claude-sonnet-4-6',
    })

    expect(environment).toMatchObject({ ...direct, E2E_LLM_MODEL: 'claude-sonnet-4-6' })
  })

  it.each([
    ['nothing is set', {}],
    ['the values are blank', { E2E_LLM_BASE_URL: ' ', LITELLM_BASE_URL: '', LITELLM_API_KEY: ' ' }],
    ['only the LiteLLM address is set', { LITELLM_BASE_URL: litellm.LITELLM_BASE_URL }],
    ['only the LiteLLM key is set', { LITELLM_API_KEY: litellm.LITELLM_API_KEY }],
    ['only the E2E address is set', { ...litellm, E2E_LLM_BASE_URL: direct.E2E_LLM_BASE_URL }],
    ['only the E2E key is set', { ...litellm, E2E_LLM_API_KEY: direct.E2E_LLM_API_KEY }],
  ])('never sends a key to another address when %s', (_case, inheritedEnvironment) => {
    const spawn = vi.fn()

    expect(() =>
      runIsolatedLane('live', 'live-manual', [], '/tmp/moldy-manifest.json', inheritedEnvironment, spawn),
    ).toThrow('주소와 키가 한 쌍으로 필요합니다')
    expect(spawn).not.toHaveBeenCalled()
  })

  it('stops before starting anything when the live model has no listed price', () => {
    const spawn = vi.fn()
    const start = () =>
      runIsolatedLane(
        'live',
        'live-manual',
        [],
        '/tmp/moldy-manifest.json',
        { ...litellm, E2E_LLM_MODEL: 'gpt-test' },
        spawn,
      )

    expect(start).toThrow('gpt-test의 토큰당 단가가 없어')
    expect(start).toThrow('claude-sonnet-5-5')
    expect(start).toThrow('backend/app/seed/e2e_llm_models.json')
    expect(spawn).not.toHaveBeenCalled()
  })

  it('lists the live tests without a connection or a price', () => {
    const suites = LIVE_E2E_CASES.map(({ spec, title }) => ({
      file: spec,
      specs: [{ title, tests: [{ projectName: 'live-manual' }] }],
    }))
    const write = vi.spyOn(process.stdout, 'write').mockReturnValue(true)
    vi.stubEnv('E2E_LLM_MODEL', 'selection-only')

    try {
      const list = () => ({ status: 0, stdout: JSON.stringify({ suites }) })
      expect(runResourceFreeLiveList('live-manual', ['--list'], list)).toBe(0)
    } finally {
      vi.unstubAllEnvs()
      write.mockRestore()
    }
  })

  it('reports the answers of a live run and says when the limit stopped it', () => {
    const runRoot = mkdtempSync(path.join(os.tmpdir(), 'moldy-live-calls-'))
    const call = { method: 'POST', path_class: 'chat_completions' }
    const log = vi.spyOn(console, 'log').mockImplementation(() => {})
    const report = (name, records, clean_stop = true) => {
      const manifest = path.join(runRoot, name)
      const status = runIsolatedLane('live', 'live-manual', [], manifest, litellm, () => {
        if (records) writeFileSync(manifest, JSON.stringify({ egress: { clean_stop, records } }))
        return { status: 1 }
      })
      expect(status).toBe(1)
      return log.mock.calls.splice(0).flat().join('\n')
    }

    try {
      const withinLimit = report('within.json', [
        { ...call, status: 200, count: 192 },
        { ...call, status: 429, count: 4 },
        { ...call, status: 503, count: 2 },
      ])
      const stopped = report('stopped.json', [
        { ...call, status: 200, count: 247 },
        { ...call, path_class: 'call_limit_denied', status: 403, count: 3 },
      ])

      expect(withinLimit).toContain('실제 모델이 답한 호출: 192번')
      expect(withinLimit).not.toContain('호출 한도를 다 썼습니다')
      expect(stopped).toContain('실제 모델이 답한 호출: 247번')
      expect(stopped).toContain('호출 한도를 다 썼습니다')
      expect(stopped).not.toContain(origin)
      expect(report('crashed.json', [], false)).toContain('확인하지 못했습니다')
      expect(report('never-started.json')).toBe('')
    } finally {
      log.mockRestore()
      rmSync(runRoot, { recursive: true, force: true })
    }
  })

  it('passes the capture tour only as its exact scripted-capture opt-in', () => {
    const inheritedEnvironment = { E2E_CAPTURE_TOUR: '1' }

    const environment = buildE2ELauncherEnvironment(
      'scripted',
      'scripted-capture',
      inheritedEnvironment,
    )

    expect(environment.E2E_CAPTURE_TOUR).toBe('1')
  })

  it('sends a validated attempt cap only to the live launcher', () => {
    const settings = {
      E2E_LLM_BASE_URL: 'https://litellm.example.test/v1',
      E2E_LLM_API_KEY: 'live-connection-key',
      E2E_LLM_MODEL: 'claude-sonnet-5-5',
      E2E_LOCAL_SLOT: '13',
      E2E_DATABASE_SUFFIX: 'abcd_c',
      E2E_LLM_MAX_CALLS: '12',
    }
    expect(buildE2ELauncherEnvironment('live', 'live-manual', settings)).toMatchObject(settings)
    expect(buildE2ELauncherEnvironment('scripted', 'scripted-full', settings)).not.toHaveProperty(
      'E2E_LLM_MAX_CALLS',
    )
    for (const value of ['', ' ', '0', '-1', '2.5', '1e3', '9007199254740992']) {
      expect(() =>
        buildE2ELauncherEnvironment('live', 'live-manual', {
          ...settings,
          E2E_LLM_MAX_CALLS: value,
        }),
      ).toThrow('Invalid E2E_LLM_MAX_CALLS')
    }
  })

  it('passes an exact owned-loopback opt-in for a live launcher', () => {
    const inheritedEnvironment = {
      E2E_LLM_BASE_URL: 'https://litellm.example.test/v1',
      E2E_LLM_API_KEY: 'live-connection-key',
      E2E_LLM_MODEL: 'claude-sonnet-5-5',
      E2E_EGRESS_ALLOW_OWNED_LOOPBACK: '1',
    }

    const environment = buildE2ELauncherEnvironment('live', 'live-manual', inheritedEnvironment)

    expect(environment.E2E_EGRESS_ALLOW_OWNED_LOOPBACK).toBe('1')
  })

  it('drops a noncanonical owned-loopback opt-in from a live launcher', () => {
    const inheritedEnvironment = {
      E2E_LLM_BASE_URL: 'https://litellm.example.test/v1',
      E2E_LLM_API_KEY: 'live-connection-key',
      E2E_LLM_MODEL: 'claude-sonnet-5-5',
      E2E_EGRESS_ALLOW_OWNED_LOOPBACK: 'true',
    }

    const environment = buildE2ELauncherEnvironment('live', 'live-manual', inheritedEnvironment)

    expect(environment.E2E_EGRESS_ALLOW_OWNED_LOOPBACK).toBeUndefined()
  })

  it('spawns the direct scripted lifecycle command with the filtered environment', () => {
    const launches = []
    const inheritedEnvironment = {
      PATH: process.env.PATH ?? '',
      DOCKER_HOST: 'tcp://127.0.0.1:65535',
      OPENAI_API_KEY: 'provider-sentinel',
      TAVILY_API_KEY: 'tool-sentinel',
    }

    const status = runIsolatedLane(
      'scripted',
      'scripted-smoke',
      [],
      '/tmp/moldy-manifest.json',
      inheritedEnvironment,
      (...arguments_) => {
        launches.push(arguments_)
        return { status: 0 }
      },
    )

    expect(status).toBe(0)
    expect(launches).toHaveLength(1)
    const [, , options] = launches[0]
    expect(options.env.OPENAI_API_KEY).toBeUndefined()
    expect(options.env.TAVILY_API_KEY).toBeUndefined()
    expect(options.env.DOCKER_HOST).toBeUndefined()
    expect(options.env.E2E_RUN_MANIFEST).toBe('/tmp/moldy-manifest.json')
  })

  it('rejects duplicate live selection identities instead of collapsing them', () => {
    const report = {
      suites: [
        {
          specs: [
            {
              file: 'e2e/builder.spec.ts',
              title: 'starts a session and runs the build pipeline from an initial message',
              tests: [{ projectName: 'live-manual' }, { projectName: 'live-manual' }],
            },
          ],
        },
      ],
    }

    expect(() => collectJsonNodes(report)).toThrow('duplicate live selection identity')
  })

  it('isolates non-capture Playwright output from exportable results', () => {
    const runRoot = mkdtempSync(path.join(os.tmpdir(), 'moldy-artifact-output-'))
    for (const relative of [
      'frontend/auth/scripted-smoke',
      'frontend/.next/scripted-smoke',
      'frontend/test-results/scripted-smoke',
      'frontend/auth/scripted-capture',
      'frontend/.next/scripted-capture',
      'frontend/test-results/scripted-capture',
      'frontend/playwright-artifacts/scripted-smoke',
    ]) {
      mkdirSync(path.join(runRoot, relative), { recursive: true })
    }
    const environment = { MOLDY_TEST_RUN_ROOT: runRoot }

    const isolatedOutput = getPlaywrightArtifactsDirectory(
      'scripted',
      environment,
      'scripted-smoke',
    )
    const captureOutput = getPlaywrightArtifactsDirectory(
      'scripted',
      environment,
      'scripted-capture',
    )

    const resolvedRunRoot = realpathSync(runRoot)
    expect(isolatedOutput).toBe(
      path.join(resolvedRunRoot, 'frontend/playwright-artifacts/scripted-smoke'),
    )
    expect(isolatedOutput).not.toContain('frontend/test-results/scripted-smoke')
    expect(captureOutput).toBe(
      path.join(resolvedRunRoot, 'frontend/test-results/scripted-capture/playwright-artifacts'),
    )

    rmSync(isolatedOutput, { recursive: true })
    const recreatedOutput = getPlaywrightArtifactsDirectory(
      'scripted',
      environment,
      'scripted-smoke',
    )

    expect(recreatedOutput).toBe(isolatedOutput)

    writeFileSync(recreatedOutput, 'not-a-directory')
    expect(() =>
      getPlaywrightArtifactsDirectory('scripted', environment, 'scripted-smoke'),
    ).toThrow('without symbolic links')
    rmSync(recreatedOutput)
    symlinkSync(path.join(runRoot, 'frontend/test-results/scripted-smoke'), recreatedOutput, 'dir')
    expect(() =>
      getPlaywrightArtifactsDirectory('scripted', environment, 'scripted-smoke'),
    ).toThrow('without symbolic links')
    rmSync(runRoot, { recursive: true, force: true })
  })

  it.each(['E2E_LLM_BASE_URL', 'E2E_LLM_API_KEY', 'E2E_LLM_MODEL'])(
    'rejects a live lane when %s is missing',
    (missingName) => {
      const incompleteEnvironment = {
        E2E_LLM_BASE_URL: 'https://litellm.example.test/v1',
        E2E_LLM_API_KEY: 'secret-not-logged',
        E2E_LLM_MODEL: 'gpt-test',
      }
      delete incompleteEnvironment[missingName]

      expect(() => buildLaneEnvironment('live', incompleteEnvironment)).toThrow(
        'E2E_LLM_BASE_URL, E2E_LLM_API_KEY, and E2E_LLM_MODEL',
      )
    },
  )

  it('returns a stable safe authentication failure from the observable status', () => {

    const failure = authenticationSetupFailure('E2E authentication setup', 401)

    expect(failure.message).toBe('E2E authentication setup failed (401).')
    expect(failure.message).not.toContain('secret')
  })

  it('selects a real model only in the live lane', () => {
    const liveEnvironment = {
      E2E_LLM_BASE_URL: 'https://litellm.example.test/v1',
      E2E_LLM_API_KEY: 'secret-not-logged',
      E2E_LLM_MODEL: 'gpt-test',
    }

    const environment = buildLaneEnvironment('live', liveEnvironment)

    expect(environment.E2E_SCRIPTED_MODEL_ENABLED).toBe('false')
    expect(environment.E2E_FRONTEND_PORT).toBe('3200')
    expect(environment.E2E_BACKEND_PORT).toBe('8201')
    expect(environment.E2E_PROJECT).toBe('live-manual')
  })

  it('rejects a backend lane without explicit async and sync URLs', () => {
    const incompleteEnvironment = {
      DATABASE_URL: 'postgresql+asyncpg://moldy:moldy@localhost:5433/moldy',
    }

    expect(() => assertIsolatedDatabaseEnvironment('scripted', incompleteEnvironment)).toThrow(
      'DATABASE_URL and DATABASE_URL_SYNC',
    )
  })

  it('rejects database URLs with different targets', () => {
    const mismatchedEnvironment = {
      DATABASE_URL: 'postgresql+asyncpg://moldy:moldy@localhost:5433/moldy_e2e_scripted_local',
      DATABASE_URL_SYNC: 'postgresql://moldy:moldy@localhost:5433/moldy_e2e_scripted_other',
    }

    expect(() => assertIsolatedDatabaseEnvironment('scripted', mismatchedEnvironment)).toThrow(
      'same host, port, and database',
    )
  })

  it('contains only the eight explicitly selected live scenarios', () => {

    expect(LIVE_E2E_CASES).toEqual([
      {
        spec: 'e2e/builder.spec.ts',
        title: 'starts a session and runs the build pipeline from an initial message',
      },
      {
        spec: 'e2e/agent-live-quality.spec.ts',
        title: 'follows a bounded instruction through a live model chat',
      },
      { spec: 'e2e/team-messaging-live.spec.ts', title: 'L01 · 메인에게 범위 확인' },
      { spec: 'e2e/team-messaging-live.spec.ts', title: 'L02 · 형제에게 직접 질문' },
      { spec: 'e2e/team-messaging-live.spec.ts', title: 'L03 · 같은 이름의 두 작업' },
      { spec: 'e2e/team-messaging-live.spec.ts', title: 'L04 · 사용자 판단과 재개' },
      { spec: 'e2e/team-messaging-live.spec.ts', title: 'L05 · 중지와 늦은 회신' },
      { spec: 'e2e/team-messaging-live.spec.ts', title: 'L06 · 도구를 지정하지 않은 협업' },
    ])
    expect(LIVE_E2E_SPECS).toEqual([
      'e2e/builder.spec.ts',
      'e2e/agent-live-quality.spec.ts',
      'e2e/team-messaging-live.spec.ts',
    ])
    expect(LIVE_E2E_SPEC_GLOBS).toEqual([
      '**/builder.spec.ts',
      '**/agent-live-quality.spec.ts',
      '**/team-messaging-live.spec.ts',
    ])
  })

  it('creates a regex-escaped, end-anchored filter for every exact live title', () => {
    const customCases = [{ spec: 'e2e/example.spec.ts', title: 'keeps (only) $5 [safe]?' }]

    const filter = buildExactLiveTitleFilter(customCases)

    expect(filter).toBe('keeps \\(only\\) \\$5 \\[safe\\]\\?$')
    expect(new RegExp(filter).test('suite keeps (only) $5 [safe]?')).toBe(true)
    expect(new RegExp(filter).test('keeps (only) $5 [safe]')).toBe(false)
    expect(new RegExp(filter).test('keeps (only) $5 [safe]? extra')).toBe(false)
  })

  it('validates the exact project set and lane-compatible defaults', () => {

    const scriptedProject = resolveE2EProject('scripted')
    const liveProject = resolveE2EProject('live')

    expect(E2E_PROJECTS).toEqual([
      'scripted-smoke',
      'scripted-full',
      'scripted-capture',
      'live-manual',
      'scripted-protected-webkit',
    ])
    expect(scriptedProject).toBe('scripted-full')
    expect(liveProject).toBe('live-manual')
    expect(resolveE2EProject('scripted', 'scripted-capture')).toBe('scripted-capture')
    expect(() => resolveE2EProject('scripted', 'live-manual')).toThrow(
      'not valid for the scripted lane',
    )
    expect(() => resolveE2EProject('live', 'unknown')).toThrow('unknown E2E project')
  })

  it('keeps only the standard chat E2E commands', () => {
    const packageJson = JSON.parse(readFileSync(path.join(frontendRoot, 'package.json'), 'utf8'))
    expect(packageJson.scripts['test:e2e:langgraph-v3']).toBeUndefined()
    expect(packageJson.scripts['test:e2e:legacy']).toBeUndefined()
    expect(packageJson.scripts['test:e2e:chat-transcript-stability']).toContain(
      'node scripts/run-e2e-lane.mjs scripted',
    )
  })

  it('rejects CLI selection and execution overrides outside the lane contract', () => {
    const expectedProject = 'scripted-full'

    expect(() =>
      validatePlaywrightCliArguments(
        'scripted',
        expectedProject,
        ['test', '--project=scripted-full', '--workers=1', '--retries=0', 'e2e/smoke.spec.ts'],
        false,
      ),
    ).not.toThrow()
    expect(() =>
      validatePlaywrightCliArguments(
        'scripted',
        expectedProject,
        ['test', '--project=live-manual'],
        false,
      ),
    ).toThrow('requires --project=scripted-full')
    expect(() =>
      validatePlaywrightCliArguments(
        'scripted',
        expectedProject,
        ['test', '--project=scripted-capture'],
        false,
      ),
    ).toThrow('requires --project=scripted-full')
    expect(() =>
      validatePlaywrightCliArguments(
        'scripted',
        expectedProject,
        ['test', '--project=scripted-full', '--workers=2'],
        false,
      ),
    ).toThrow('workers=1')
    expect(() =>
      validatePlaywrightCliArguments(
        'scripted',
        expectedProject,
        ['test', '--project=scripted-full', '--retries=1'],
        false,
      ),
    ).toThrow('retries=0')
    expect(() =>
      validatePlaywrightCliArguments(
        'scripted',
        expectedProject,
        ['test', '--project=scripted-full', '--ui'],
        false,
      ),
    ).toThrow('does not allow --ui')
    expect(() =>
      validatePlaywrightCliArguments(
        'scripted',
        expectedProject,
        ['test', '--project=scripted-full', '--reporter=json'],
        false,
      ),
    ).toThrow('does not allow --reporter')
    expect(() =>
      validatePlaywrightCliArguments(
        'scripted',
        expectedProject,
        ['test', '--project=scripted-full', 'e2e/../operator-screens.spec.ts'],
        false,
      ),
    ).toThrow('normalized scripted spec selection')
    expect(() =>
      validatePlaywrightCliArguments(
        'live',
        'live-manual',
        ['test', '--project=live-manual', 'e2e/builder.spec.ts'],
        false,
      ),
    ).toThrow('does not allow direct spec or title selection')
  })

  it('allows the resource-free selection-only list receipt path and nothing broader', () => {
    const arguments_ = [
      'test',
      '--project=live-manual',
      '--workers=1',
      '--retries=0',
      '--reporter=json',
      '--list',
    ]

    expect(() =>
      validatePlaywrightCliArguments('live', 'live-manual', arguments_, true),
    ).not.toThrow()
    expect(() =>
      validatePlaywrightCliArguments('live', 'live-manual', arguments_.slice(0, -1), true),
    ).toThrow('requires --list')
    expect(() =>
      validatePlaywrightCliArguments(
        'live',
        'live-manual',
        [...arguments_.slice(0, -1), '--grep', 'anything', '--list'],
        true,
      ),
    ).toThrow('does not allow --grep')
  })

  it('builds a worker environment from the explicit run-scoped allowlist', () => {
    const inheritedEnvironment = {
      DATABASE_URL: 'postgresql+asyncpg://moldy:moldy@localhost:5433/moldy_e2e_live_unit',
      DATABASE_URL_SYNC: 'postgresql://moldy:moldy@localhost:5433/moldy_e2e_live_unit',
      ENCRYPTION_KEYS: 'test-encryption-key',
      JWT_SECRET: 'test-jwt-secret',
      E2E_LLM_BASE_URL: 'http://127.0.0.1:4567/v1',
      E2E_LLM_API_KEY: 'proxy-token',
      E2E_LLM_MODEL: 'test-model',
      OPENAI_API_KEY: 'provider-secret',
      TAVILY_API_KEY: 'tool-secret',
      OTEL_EXPORTER_OTLP_HEADERS: 'telemetry-secret',
      E2E_EGRESS_UPSTREAM_API_KEY: 'upstream-secret',
      NODE_OPTIONS: '--trace-warnings',
      PW_SKIP_BACKEND: '1',
      PATH: process.env.PATH ?? '',
    }

    const environment = sanitizePlaywrightEnvironment('live', inheritedEnvironment, 'live-manual')

    expect(environment).toMatchObject({
      DATABASE_URL: inheritedEnvironment.DATABASE_URL,
      DATABASE_URL_SYNC: inheritedEnvironment.DATABASE_URL_SYNC,
      ENCRYPTION_KEYS: inheritedEnvironment.ENCRYPTION_KEYS,
      JWT_SECRET: inheritedEnvironment.JWT_SECRET,
      E2E_LLM_API_KEY: 'proxy-token',
    })
    expect(environment.OPENAI_API_KEY).toBeUndefined()
    expect(environment.TAVILY_API_KEY).toBeUndefined()
    expect(environment.OTEL_EXPORTER_OTLP_HEADERS).toBeUndefined()
    expect(environment.E2E_EGRESS_UPSTREAM_API_KEY).toBeUndefined()
    expect(environment.NODE_OPTIONS).toBeUndefined()
    expect(environment.PW_SKIP_BACKEND).toBeUndefined()
  })

  it('replaces live model inputs during resource-free selection', () => {
    const inheritedEnvironment = {
      E2E_LLM_BASE_URL: 'https://litellm.example.test/v1',
      E2E_LLM_API_KEY: 'upstream-secret',
      E2E_LLM_MODEL: 'upstream-model',
      E2E_SELECTION_ONLY: '1',
    }

    const environment = sanitizePlaywrightEnvironment('live', inheritedEnvironment, 'live-manual')

    expect(environment.E2E_LLM_BASE_URL).toBe('http://127.0.0.1:1/v1')
    expect(environment.E2E_LLM_API_KEY).toBe('selection-only')
    expect(environment.E2E_LLM_MODEL).toBe('selection-only')
  })

  it('allows only the capture tour opt-in value for the capture project', () => {
    const enabledCapture = { E2E_CAPTURE_TOUR: '1' }

    expect(
      sanitizePlaywrightEnvironment('scripted', enabledCapture, 'scripted-capture'),
    ).toMatchObject({ E2E_CAPTURE_TOUR: '1' })
    expect(() =>
      sanitizePlaywrightEnvironment('scripted', { E2E_CAPTURE_TOUR: 'true' }, 'scripted-capture'),
    ).toThrow('E2E_CAPTURE_TOUR=1')
    expect(() =>
      sanitizePlaywrightEnvironment('scripted', enabledCapture, 'scripted-full'),
    ).toThrow('only valid for scripted-capture')
  })

  it('rejects a live worker that tries to reach the upstream instead of its local proxy', () => {
    const inheritedEnvironment = {
      E2E_LLM_BASE_URL: 'https://litellm.example.test/v1',
      E2E_LLM_API_KEY: 'upstream-secret',
      E2E_LLM_MODEL: 'upstream-model',
    }

    expect(() =>
      sanitizePlaywrightEnvironment('live', inheritedEnvironment, 'live-manual'),
    ).toThrow('local egress proxy')
  })

  it('removes the package-manager argument separator before invoking Playwright', () => {
    const forwardedArguments = ['--', '--list']

    const playwrightArguments = normalizePlaywrightArguments(forwardedArguments)

    expect(playwrightArguments).toEqual(['--list'])
  })

  it('keeps explicit port overrides for each lane', () => {
    const overrides = { E2E_FRONTEND_PORT: '3300', E2E_BACKEND_PORT: '8301' }

    const environment = buildLaneEnvironment('live', {
      ...overrides,
      E2E_LLM_BASE_URL: 'https://litellm.example.test/v1',
      E2E_LLM_API_KEY: 'secret-not-logged',
      E2E_LLM_MODEL: 'gpt-test',
    })

    expect(environment).toMatchObject(overrides)
    expect(getLaneDefaultPorts('scripted')).toEqual({ frontend: '3100', backend: '8101' })
    expect(getLaneDefaultPorts('live')).toEqual({ frontend: '3200', backend: '8201' })
  })

  it('namespaces auth state and Playwright output by lane while preserving an explicit auth override', () => {
    const scripted = buildLaneEnvironment('scripted', {})
    const live = buildLaneEnvironment('live', {
      E2E_LLM_BASE_URL: 'https://litellm.example.test/v1',
      E2E_LLM_API_KEY: 'secret-not-logged',
      E2E_LLM_MODEL: 'gpt-test',
    })

    expect(buildLaneEnvironment('scripted', {}, 'scripted-smoke').CHAT_STEER_ENABLED).toBe('false')
    expect(live.CHAT_STEER_ENABLED).toBe('false')
    expect(buildLaneEnvironment('scripted', {}, 'scripted-full').CHAT_STEER_ENABLED).toBe('true')
    expect(scripted.NEXT_PUBLIC_CHAT_STEER_ENABLED).toBeUndefined()

    const scriptedAuthPath = getE2EAuthStatePath('scripted', scripted)
    const liveAuthPath = getE2EAuthStatePath('live', live)

    expect(scriptedAuthPath).toBe('./e2e/.auth/scripted-user.json')
    expect(liveAuthPath).toBe('./e2e/.auth/live-user.json')
    expect(scripted.E2E_AUTH_STATE_PATH).toBe(scriptedAuthPath)
    expect(live.E2E_AUTH_STATE_PATH).toBe(liveAuthPath)
    expect(scriptedAuthPath).not.toBe(liveAuthPath)
    expect(getE2EAuthStatePath('live', { E2E_AUTH_STATE_PATH: './tmp/live-auth.json' })).toBe(
      './tmp/live-auth.json',
    )
  })

  it('rejects driver and database-name contracts that could target a shared database', () => {
    const unsafeEnvironment = {
      DATABASE_URL: 'postgresql://moldy:moldy@localhost:5433/moldy',
      DATABASE_URL_SYNC: 'postgresql://moldy:moldy@localhost:5433/moldy',
    }

    expect(() => assertIsolatedDatabaseEnvironment('scripted', unsafeEnvironment)).toThrow(
      'postgresql+asyncpg',
    )

    const checkpointerIncompatibleEnvironment = {
      DATABASE_URL: 'postgresql+asyncpg://moldy:moldy@localhost:5433/moldy_e2e_scripted_local',
      DATABASE_URL_SYNC: 'postgresql+psycopg://moldy:moldy@localhost:5433/moldy_e2e_scripted_local',
    }
    expect(() =>
      assertIsolatedDatabaseEnvironment('scripted', checkpointerIncompatibleEnvironment),
    ).toThrow('postgresql://')

    const sharedNameEnvironment = {
      DATABASE_URL: 'postgresql+asyncpg://moldy:moldy@localhost:5433/moldy',
      DATABASE_URL_SYNC: 'postgresql://moldy:moldy@localhost:5433/moldy',
    }
    expect(() => assertIsolatedDatabaseEnvironment('scripted', sharedNameEnvironment)).toThrow(
      'moldy_e2e_scripted',
    )

    const lookalikeNameEnvironment = {
      DATABASE_URL: 'postgresql+asyncpg://moldy:moldy@localhost:5433/moldy_e2e_scriptedshared',
      DATABASE_URL_SYNC: 'postgresql://moldy:moldy@localhost:5433/moldy_e2e_scriptedshared',
    }
    expect(() => assertIsolatedDatabaseEnvironment('scripted', lookalikeNameEnvironment)).toThrow(
      'moldy_e2e_scripted',
    )
  })

  it('preserves default bytes and safe explicit path precedence', () => {

    const defaults = getE2ERunPaths('live', {})
    const overridden = getE2ERunPaths('live', { E2E_AUTH_STATE_PATH: './tmp/live-auth.json' })

    expect(defaults).toEqual({
      authStatePath: './e2e/.auth/live-user.json',
      buildDir: '.next',
      resultsDir: 'test-results/live',
    })
    expect(getPlaywrightArtifactsDirectory('live', {}, 'live-manual')).toBe(
      'test-results/live/playwright-artifacts',
    )
    expect(overridden.authStatePath).toBe('./tmp/live-auth.json')
  })
})
