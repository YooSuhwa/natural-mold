import { defineConfig } from '@playwright/test'
import path from 'node:path'
import { chromiumTrustArgs } from './scripts/portless-browser.mjs'

import {
  assertIsolatedDatabaseEnvironment,
  buildBackendWebServerCommand,
  buildExactLiveTitleFilter,
  buildFrontendWebServerCommand,
  buildJobWorkerCommand,
  buildPlaywrightProjectUse,
  E2E_PROJECTS,
  getE2EAuthStatePath,
  getE2ERunPaths,
  getLaneDefaultPorts,
  getPlaywrightExecutionPolicy,
  getPlaywrightWebServerTimeout,
  JOB_WORKER_READY,
  getPlaywrightArtifactsDirectory,
  LIVE_E2E_SPEC_GLOBS,
  resolveConfiguredE2EProject,
  sanitizePlaywrightEnvironment,
} from './scripts/e2e-lane-contract.mjs'
import {
  GATEWAY_MODEL_SPECS,
  INDEPENDENT_JOB_SPEC,
  attachmentSearchEnvironment,
  gatewayModelBackendEnvironment,
  independentJobBackendEnvironment,
} from './scripts/e2e-lane-runtime.mjs'

const selectionOnly = process.env.E2E_SELECTION_ONLY === '1'
const configuredE2eLane = process.env.E2E_LANE
const e2eLane = configuredE2eLane || 'scripted'
if (configuredE2eLane && e2eLane !== 'scripted' && e2eLane !== 'live') {
  throw new Error('E2E_LANE must be scripted or live.')
}
const e2eProject = resolveConfiguredE2EProject(e2eLane, process.env, process.argv.slice(2))
const office = process.env.E2E_DOCUMENT_ENGINE_IMAGE
const hangul = process.env.E2E_DOCUMENT_HANGUL_IMAGE
const requireEngines = Boolean(office || hangul)
const printImage = process.env.E2E_DOCUMENT_PRINT_IMAGE
if (printImage !== undefined && (!requireEngines || !/^sha256:[a-f0-9]{64}$/.test(printImage))) {
  throw new Error('Printing requires a local print image and both document engines.')
}
const word = e2eProject === 'scripted-full' && process.env.E2E_DOCUMENT_WORD === 'enabled'
const slides = e2eProject === 'scripted-full' && process.env.E2E_DOCUMENT_SLIDES === 'enabled'
const sheetCharts = requireEngines && process.env.E2E_DOCUMENT_SHEET_CHARTS === 'enabled'
const hangulPdf = requireEngines && process.env.E2E_DOCUMENT_HANGUL_PDF === 'enabled'
const hangulImport = requireEngines && process.env.E2E_DOCUMENT_HANGUL_IMPORT !== 'disabled'
if (requireEngines && (e2eProject !== 'scripted-full' ||
  ![office, hangul].every(pin => pin && /^sha256:[0-9a-f]{64}$/.test(pin)))) {
  throw new Error('Two local image IDs are required in scripted-full.')
}
const documentEditorEnv = e2eLane === 'scripted' && e2eProject === 'scripted-full'
  ? { ARTIFACT_REVISIONS: 'true', DOCUMENT_EDITOR_ENABLED: 'true',
    ...(office && hangul ? { ...(printImage ? { DOCUMENT_PRINT_IMAGE: printImage } : {}), DOCUMENT_ENGINE_IMAGE: office, DOCUMENT_HANGUL_IMAGE: hangul, DOCUMENT_WORD_IMPORT_ENABLED: 'true', DOCUMENT_SHEET_CHARTS_ENABLED: String(sheetCharts), DOCUMENT_SLIDE_CHARTS_ENABLED: String(slides), DOCUMENT_HANGUL_IMPORT_ENABLED: String(hangulImport), DOCUMENT_HANGUL_PDF_ENABLED: String(hangulPdf), DOCUMENT_READ_V2:'true', DOCUMENT_PARSE_FORMATS: 'pptx,docx,xlsx,hwp,hwpx' } : {}) }
  : undefined
const timeLimitMinutes = Number(process.env.E2E_TIME_LIMIT_MINUTES ?? '0')
const args = process.argv.slice(2)
const gatewayModelEnv = gatewayModelBackendEnvironment(e2eProject, args)
const independentJobEnv = independentJobBackendEnvironment(e2eProject, args)
const sandboxImage = process.env.SKILL_SANDBOX_IMAGE
const sandboxEnv: Record<string,string> = e2eLane === 'scripted' && process.env.MOLDY_TEST_RUN_ROOT &&
  sandboxImage && /^sha256:[0-9a-f]{64}$/.test(sandboxImage)
  ? { SKILL_SANDBOX_IMAGE: sandboxImage }
  : {}
const sessionEnv = { ACCESS_TOKEN_EXPIRE_MINUTES: '240', CSRF_TOKEN_EXPIRE_MINUTES: '240' }
const backendEnv = { ...sessionEnv, ...sandboxEnv, ...gatewayModelEnv, ...independentJobEnv, ...attachmentSearchEnvironment(e2eProject, args), ...documentEditorEnv }
const workerEnvironment = sanitizePlaywrightEnvironment(e2eLane, process.env, e2eProject)
for (const name of Object.keys(process.env)) delete process.env[name]
Object.assign(process.env, workerEnvironment)
const fixtureLocale = process.env.E2E_FIXTURE_LOCALE
if (fixtureLocale && process.env.E2E_CAPTURE_TOUR === '1') {
  throw new Error('Run the localized screenshots and the full Korean capture tour separately.')
}
if (fixtureLocale && (e2eProject !== 'scripted-capture' || !['ko', 'en'].includes(fixtureLocale))) {
  throw new Error('E2E_FIXTURE_LOCALE must be ko or en and requires scripted-capture.')
}

const skipBackend = false
const defaultPorts = getLaneDefaultPorts(e2eLane)
const authStatePath = getE2EAuthStatePath(e2eLane, process.env, e2eProject)
const runPaths = getE2ERunPaths(e2eLane, process.env, e2eProject)
const playwrightArtifactsDirectory = getPlaywrightArtifactsDirectory(
  e2eLane,
  process.env,
  e2eProject,
)
const executionPolicy = getPlaywrightExecutionPolicy()
const webServerTimeout = getPlaywrightWebServerTimeout()
const backendSourceRoot = process.env.MOLDY_BACKEND_SOURCE_ROOT ?? path.resolve('../backend')
if (process.env.MOLDY_TEST_RUN_ROOT && !path.isAbsolute(backendSourceRoot)) {
  throw new Error('MOLDY_BACKEND_SOURCE_ROOT must be absolute in isolated mode.')
}
const frontendPort = Number(process.env.E2E_FRONTEND_PORT ?? defaultPorts.frontend)
const backendPort = Number(process.env.E2E_BACKEND_PORT ?? defaultPorts.backend)
process.env.E2E_FRONTEND_PORT = String(frontendPort)
process.env.E2E_BACKEND_PORT = String(backendPort)
process.env.E2E_AUTH_STATE_PATH = authStatePath
process.env.E2E_NEXT_BUILD_DIR = runPaths.buildDir
process.env.E2E_RESULTS_DIR = runPaths.resultsDir
process.env.E2E_PROJECT = e2eProject
const baseURL = process.env.E2E_BASE_URL ?? `http://localhost:${frontendPort}`
const apiBaseURL = process.env.E2E_API_BASE_URL ?? `http://localhost:${backendPort}`
const protectedHttps = process.env.E2E_PROTECTED_HTTPS === '1'
if (protectedHttps && (baseURL !== 'https://127.0.0.1:8443' || apiBaseURL !== baseURL || !process.env.E2E_BROWSER_WS || !process.env.NODE_EXTRA_CA_CERTS)) {
  throw new Error('Protected browser requires the isolated HTTPS runner')
}
const portless = process.env.E2E_PORTLESS === '1'
const corsOrigins = protectedHttps || portless ? baseURL : `http://localhost:${frontendPort},http://127.0.0.1:${frontendPort}`
const testTimeout = Number(process.env.E2E_TEST_TIMEOUT_MS ?? '60000')

if (!selectionOnly && !skipBackend) assertIsolatedDatabaseEnvironment(e2eLane, process.env)

if (
  e2eLane === 'live' &&
  (!process.env.E2E_LLM_BASE_URL || !process.env.E2E_LLM_API_KEY || !process.env.E2E_LLM_MODEL)
) {
  throw new Error(
    'The live E2E lane requires E2E_LLM_BASE_URL, E2E_LLM_API_KEY, and E2E_LLM_MODEL.',
  )
}

const frontendEnv: Record<string, string> = { NEXT_PUBLIC_MOLDY_CHART: String(sheetCharts), NEXT_PUBLIC_MOLDY_SLIDES: String(slides), NEXT_PUBLIC_MOLDY_WORD: String(word) }
const runtimeWebServers = [
  ...(portless ? [{
    command: 'node "$MOLDY_BACKEND_SOURCE_ROOT/../scripts/portless-test.mjs"',
    port: Number(new URL(baseURL).port),
    reuseExistingServer: false,
    timeout: webServerTimeout,
  }] : []),
  ...(protectedHttps ? [{ command: 'node scripts/e2e-protected-proxy.mjs',port:8443,reuseExistingServer:false,timeout:webServerTimeout }] : []),
  ...(skipBackend
    ? []
    : [
        {
          command: buildBackendWebServerCommand(
            e2eLane,
            process.env.E2E_SKILL_EVALUATION_ENABLED === 'true',
            corsOrigins,
            backendPort,
          ) + (protectedHttps ? ' --no-access-log' : ''),
          cwd: backendSourceRoot,
          env: backendEnv,
          port: backendPort,
          reuseExistingServer: false,
          timeout: webServerTimeout,
        },
        ...[false, true].map((runWorker) => ({
          command: buildJobWorkerCommand(e2eLane, runWorker),
          cwd: backendSourceRoot,
          env: backendEnv,
          wait: { stderr: JOB_WORKER_READY },
          timeout: webServerTimeout,
        })),
      ]),
  {
    command: buildFrontendWebServerCommand(apiBaseURL, frontendPort) + (portless ? ' --hostname 127.0.0.1' : ''),
    env: frontendEnv,
    port: frontendPort,
    reuseExistingServer: false,
    timeout: webServerTimeout,
  },
]

const legacyCaptureSpecGlobs = [
  '**/captures/**/*.spec.ts',
  '**/chat-langgraph-v3-visual-matrix.spec.ts',
]
const runtimePolicyCaptureSpecGlobs = [
  '**/agent-settings.spec.ts',
  '**/runtime-todo-policy.spec.ts',
  '**/runtime-filesystem-policy.spec.ts',
  '**/chat-compaction.spec.ts',
  '**/chat-mcp-apps.spec.ts',
  '**/chat-commands-context.spec.ts',
  '**/chat-dictation.spec.ts',
  '**/chat-message-queue.spec.ts',
  '**/chat-run-summary.spec.ts',
  '**/chat-recovery-discovery.spec.ts',
]
const scriptedFullIgnore = [
  ...(protectedHttps ? [] : ['**/protected-files.spec.ts', '**/gateway-controls-new-company.spec.ts']),
  '**/account-mail.spec.ts',
  ...(process.env.E2E_CHAT_GOAL_NOTIFICATIONS === '1'
    ? []
    : [
        '**/chat-goal-approval-notification.spec.ts',
        '**/chat-goal-notifications.spec.ts',
        '**/chat-goal-steer-notice.spec.ts',
      ]),
  ...(process.env.E2E_ORG_AUTHZ === '1' ? [] : ['**/a11y/org-authz-axe.spec.ts']),
  ...(gatewayModelEnv ? [] : GATEWAY_MODEL_SPECS.map((spec) => `**/${path.posix.basename(spec)}`)),
  ...(independentJobEnv ? [] : [`**/${path.posix.basename(INDEPENDENT_JOB_SPEC)}`]),
  '**/deep-research-upgrade-fallback.spec.ts',
  ...LIVE_E2E_SPEC_GLOBS,
  ...legacyCaptureSpecGlobs,
  '**/chat-surfaces-live-captures.spec.ts',
  '**/manual/**',
  '**/manual*.spec.ts',
]
const resourceCaptureSpecGlobs = [
  '**/chat-side-chat.spec.ts',
  '**/profile-personalization.spec.ts',
  '**/agent-mcp-attachment.spec.ts',
  '**/tool-search.spec.ts',
  '**/marketplace-publish-moderation.spec.ts',
]
const projects = [
  {
    name: E2E_PROJECTS[0],
    testMatch: [
      '**/smoke.spec.ts',
      '**/ag-ui-reconnect.spec.ts',
      '**/account-mail.spec.ts',
    ],
    use: buildPlaywrightProjectUse(E2E_PROJECTS[0]),
  },
  {
    name: E2E_PROJECTS[1],
    testIgnore: scriptedFullIgnore,
    grepInvert: requireEngines ? /@no-document-engines/ : /@document-engines/,
    use: {
      ...buildPlaywrightProjectUse(E2E_PROJECTS[1]),
      ...(process.env.E2E_LOCAL_TRACE === '1' ? { trace: 'retain-on-failure' as const } : {}),
    },
  },
  {
    name: E2E_PROJECTS[2],
    testMatch: fixtureLocale
      ? ['**/captures/captures-fixture-names.spec.ts', '**/captures/captures-localized-chat.spec.ts']
      : [...legacyCaptureSpecGlobs, ...runtimePolicyCaptureSpecGlobs, ...resourceCaptureSpecGlobs],
    use: buildPlaywrightProjectUse(E2E_PROJECTS[2]),
  },
  {
    name: E2E_PROJECTS[3],
    testMatch: [...LIVE_E2E_SPEC_GLOBS],
    grep: new RegExp(buildExactLiveTitleFilter()),
    use: buildPlaywrightProjectUse(E2E_PROJECTS[3]),
  },
  {
    name: E2E_PROJECTS[4],
    testMatch: protectedHttps ? ['**/protected-files.spec.ts'] : [],
    grep: /@protected-webkit/,
    use: buildPlaywrightProjectUse(E2E_PROJECTS[4]),
  },
]

export default defineConfig({
  testDir: './e2e',
  metadata: { inspectCatalog: Boolean(sandboxEnv.SKILL_SANDBOX_IMAGE), documentReadV2: protectedHttps || (backendEnv.DOCUMENT_READ_V2 ?? 'true') === 'true', officePrint: Boolean(printImage), requireEngines, hangulImport, hangulPdf, slides, word, sheetCharts },
  outputDir: playwrightArtifactsDirectory,
  timeout: testTimeout,
  globalTimeout: timeLimitMinutes * 60_000,
  globalSetup: selectionOnly ? undefined : './e2e/global-setup.mjs',
  retries: executionPolicy.retries,
  workers: executionPolicy.workers,
  reporter: [
    ['json', { outputFile: path.join(runPaths.resultsDir, 'execution.json') }],
    ['list'],
    ['junit', { outputFile: path.join(runPaths.resultsDir, 'junit.xml') }],
  ],
  use: {
    baseURL,
    ...(portless ? { launchOptions: { args: chromiumTrustArgs(process.env.MOLDY_TEST_RUN_ROOT) } } : {}),
    ...(protectedHttps ? {connectOptions:{wsEndpoint:process.env.E2E_BROWSER_WS ?? '',exposeNetwork:'127.0.0.1'}} : {}),
    timezoneId: 'UTC',
    storageState: authStatePath,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  webServer: selectionOnly ? [] : runtimeWebServers,
  projects,
})
