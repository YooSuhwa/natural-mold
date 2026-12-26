import { readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { validateOrgAuthzOptIn } from './e2e-lane-org-authz.mjs'

export const REQUIRED_LIVE_LLM_VARIABLES = Object.freeze([
  'E2E_LLM_BASE_URL',
  'E2E_LLM_API_KEY',
  'E2E_LLM_MODEL',
])
const DEFAULT_LIVE_LLM_MODEL = 'claude-sonnet-5-5'
const DEFAULT_LIVE_LLM_MAX_CALLS = '250'
const LIVE_LLM_MODELS_FILE = 'backend/app/seed/e2e_llm_models.json'

const LANE_PROJECTS = Object.freeze({
  scripted: Object.freeze(['scripted-smoke', 'scripted-full', 'scripted-capture', 'scripted-protected-webkit']),
  live: Object.freeze(['live-manual']),
})

const DEFAULT_PROJECTS = Object.freeze({ scripted: 'scripted-full', live: 'live-manual' })

const SAFE_ENVIRONMENT_NAMES = Object.freeze(
  'ACCOUNT_MAIL_BOOTSTRAP ACCOUNT_MAIL_LOCAL_SMTP_PORT ACCOUNT_MAIL_SIGNUP_ENABLED ACCOUNT_MAIL_TEST_RECIPIENT ACCOUNT_PUBLIC_ORIGIN RESEND_FROM CI DATABASE_URL DATABASE_URL_SYNC E2E_ACCOUNT_INBOX E2E_API_BASE_URL E2E_AUTH_STATE_PATH E2E_BACKEND_PORT E2E_BASE_URL E2E_CAPTURE_TOUR E2E_CHAT_GOAL_NOTIFICATIONS E2E_EXPORT_SLUG E2E_FIXTURE_LOCALE E2E_FRONTEND_PORT E2E_NEXT_BUILD_DIR E2E_ORG_AUTHZ E2E_PROJECT E2E_RESULTS_DIR E2E_RUN_MANIFEST E2E_SELECTION_ONLY E2E_SEED_USER_ENABLED E2E_SKILL_EVALUATION_ENABLED E2E_TEST_HELPERS_ENABLED E2E_TEST_TIMEOUT_MS E2E_USER_EMAIL E2E_USER_NAME E2E_USER_PASSWORD E2E_EMAIL E2E_NAME E2E_PASSWORD ENCRYPTION_KEYS HOME INTEGRATION_DATABASE_URL JWT_SECRET LANG LC_ALL LOGNAME MOLDY_BACKEND_SOURCE_ROOT MOLDY_DISABLE_ENV_FILE MOLDY_FRONTEND_SOURCE_ROOT MOLDY_GATE_PYTHON MOLDY_TEST_RUN_ROOT PATH PLAYWRIGHT_JUNIT_OUTPUT_NAME BUN_INSTALL PYTHON_DOTENV_DISABLED RATE_LIMIT_ENABLED CHECKPOINTER_POOL_MIN_SIZE CHECKPOINTER_POOL_MAX_SIZE TEMP TMP TMPDIR TZ USER'.split(
    ' ',
  ),
)

const LAUNCHER_ENVIRONMENT_NAMES = Object.freeze(
  'CI E2E_PORTLESS E2E_PROTECTED_HTTPS E2E_CAPTURE_TOUR E2E_CHAT_GOAL_NOTIFICATIONS E2E_EXPORT_SLUG E2E_FIXTURE_LOCALE E2E_ORG_AUTHZ E2E_RUN_MANIFEST E2E_SKILL_EVALUATION_ENABLED E2E_TEST_TIMEOUT_MS GITHUB_STEP_SUMMARY HOME LANG LC_ALL LOGNAME PATH BUN_INSTALL TEMP TMP TMPDIR TZ USER XDG_RUNTIME_DIR'.split(
    ' ',
  ),
)

export const E2E_PROJECTS = Object.freeze([
  'scripted-smoke',
  'scripted-full',
  'scripted-capture',
  'live-manual',
  'scripted-protected-webkit',
])

export const LIVE_E2E_CASES = Object.freeze([
  Object.freeze({
    spec: 'e2e/builder.spec.ts',
    title: 'starts a session and runs the build pipeline from an initial message',
  }),
  Object.freeze({
    spec: 'e2e/agent-live-quality.spec.ts',
    title: 'follows a bounded instruction through a live model chat',
  }),
  Object.freeze({ spec: 'e2e/team-messaging-live.spec.ts', title: 'L01 · 메인에게 범위 확인' }),
  Object.freeze({ spec: 'e2e/team-messaging-live.spec.ts', title: 'L02 · 형제에게 직접 질문' }),
  Object.freeze({ spec: 'e2e/team-messaging-live.spec.ts', title: 'L03 · 같은 이름의 두 작업' }),
  Object.freeze({ spec: 'e2e/team-messaging-live.spec.ts', title: 'L04 · 사용자 판단과 재개' }),
  Object.freeze({ spec: 'e2e/team-messaging-live.spec.ts', title: 'L05 · 중지와 늦은 회신' }),
  Object.freeze({ spec: 'e2e/team-messaging-live.spec.ts', title: 'L06 · 도구를 지정하지 않은 협업' }),
])

export const LIVE_E2E_SPECS = Object.freeze([...new Set(LIVE_E2E_CASES.map(({ spec }) => spec))])
export const LIVE_E2E_SPEC_GLOBS = Object.freeze(
  LIVE_E2E_SPECS.map((spec) => `**/${spec.slice('e2e/'.length)}`),
)

function hasNonEmptyValue(environment, name) {
  return typeof environment[name] === 'string' && environment[name].trim().length > 0
}

function readRepositoryFile(name) {
  const scriptDir = path.dirname(fileURLToPath(import.meta.url))
  return readFileSync(path.resolve(scriptDir, '../..', name), 'utf8')
}

export function assertE2ELaneNodeVersion(version) {
  const required = readRepositoryFile('.node-version').trim()
  if (version !== `v${required}`) {
    throw new Error(
      `E2E는 Node.js ${required}으로 실행합니다. 지금 버전은 ${version}입니다.\n` +
        `nvm을 쓰면 nvm install ${required}을 실행한 뒤 다시 시작하세요.\n` +
        `nvm 명령이 없는 셸에서는 E2E 명령 앞에 PATH="$HOME/.nvm/versions/node/v${required}/bin:$PATH"를 붙이세요.`,
    )
  }
}

function resolveLiveLlmEnvironment(inheritedEnvironment) {
  const has = (name) => hasNonEmptyValue(inheritedEnvironment, name)
  const explicit = ['E2E_LLM_BASE_URL', 'E2E_LLM_API_KEY']
  const pair = explicit.some(has) ? explicit : ['LITELLM_BASE_URL', 'LITELLM_API_KEY']
  if (!pair.every(has)) {
    throw new Error(
      '실제 모델 E2E에는 주소와 키가 한 쌍으로 필요합니다. E2E_LLM_BASE_URL과 E2E_LLM_API_KEY를 함께 지정하세요. ' +
        '둘 다 비워 두면 LITELLM_BASE_URL과 LITELLM_API_KEY를 한 쌍으로 씁니다.',
    )
  }
  const model = inheritedEnvironment.E2E_LLM_MODEL?.trim() || DEFAULT_LIVE_LLM_MODEL
  const priced = Object.keys(JSON.parse(readRepositoryFile(LIVE_LLM_MODELS_FILE)))
  if (!priced.includes(model)) {
    throw new Error(
      `${model}의 토큰당 단가가 없어 실제 모델 E2E를 시작하지 않습니다. E2E_LLM_MODEL에 ${priced.join(', ')} 중 하나를 지정하거나 ` +
        `${LIVE_LLM_MODELS_FILE}에 단가를 더하세요.`,
    )
  }
  const [baseUrl, apiKey] = pair.map((name) => inheritedEnvironment[name].trim())
  return { E2E_LLM_BASE_URL: baseUrl, E2E_LLM_API_KEY: apiKey, E2E_LLM_MODEL: model }
}

export function resolveE2EProject(lane, project) {
  const projects = LANE_PROJECTS[lane]
  if (!projects) throw new Error('E2E lane must be either "scripted" or "live".')
  const resolvedProject = project || DEFAULT_PROJECTS[lane]
  if (!E2E_PROJECTS.includes(resolvedProject))
    throw new Error(`unknown E2E project: ${resolvedProject}`)
  if (!projects.includes(resolvedProject)) {
    throw new Error(`E2E project ${resolvedProject} is not valid for the ${lane} lane.`)
  }
  return resolvedProject
}

export function getLaneDefaultPorts(lane) {
  if (lane === 'scripted') return { frontend: '3100', backend: '8101' }
  if (lane === 'live') return { frontend: '3200', backend: '8201' }
  throw new Error('E2E lane must be either "scripted" or "live".')
}

export function normalizePlaywrightArguments(arguments_) {
  return arguments_[0] === '--' ? arguments_.slice(1) : arguments_
}

function readOptionValue(arguments_, index, option) {
  const argument = arguments_[index]
  if (argument === option) {
    const value = arguments_[index + 1]
    if (!value || value.startsWith('-')) throw new Error(`Playwright ${option} requires a value.`)
    return { value, nextIndex: index + 1 }
  }
  return { value: argument.slice(`${option}=`.length), nextIndex: index }
}

export function validatePlaywrightCliArguments(lane, expectedProject, rawArguments, selectionOnly) {
  const arguments_ = rawArguments[0] === 'test' ? rawArguments.slice(1) : rawArguments
  let selectedProject
  let sawList = false

  for (let index = 0; index < arguments_.length; index += 1) {
    const argument = arguments_[index]
    if (argument === '--project' || argument.startsWith('--project=')) {
      const option = readOptionValue(arguments_, index, '--project')
      if (selectedProject) throw new Error('Playwright accepts exactly one --project selection.')
      selectedProject = option.value
      index = option.nextIndex
      continue
    }
    if (argument === '--workers' || argument.startsWith('--workers=')) {
      const option = readOptionValue(arguments_, index, '--workers')
      if (option.value !== '1') throw new Error('The E2E lane requires Playwright --workers=1.')
      index = option.nextIndex
      continue
    }
    if (argument === '--retries' || argument.startsWith('--retries=')) {
      const option = readOptionValue(arguments_, index, '--retries')
      if (option.value !== '0') throw new Error('The E2E lane requires Playwright --retries=0.')
      index = option.nextIndex
      continue
    }
    if (argument === '--reporter' || argument.startsWith('--reporter=')) {
      const option = readOptionValue(arguments_, index, '--reporter')
      if (!selectionOnly || option.value !== 'json') {
        throw new Error('The E2E lane does not allow --reporter overrides.')
      }
      index = option.nextIndex
      continue
    }
    if (argument === '--list') {
      if (!selectionOnly) throw new Error('The E2E lane does not allow --list during execution.')
      sawList = true
      continue
    }
    if (
      lane === 'scripted' &&
      /^e2e\/.+\.spec\.ts$/.test(argument) &&
      argument === path.posix.normalize(argument)
    ) {
      continue
    }
    if (argument.startsWith('-')) throw new Error(`The E2E lane does not allow ${argument}.`)
    if (lane === 'scripted') {
      throw new Error('The E2E lane requires normalized scripted spec selection beneath e2e/.')
    }
    throw new Error('The E2E lane does not allow direct spec or title selection.')
  }

  if (selectedProject !== expectedProject) {
    throw new Error(`The ${lane} E2E lane requires --project=${expectedProject}.`)
  }
  if (selectionOnly && !sawList) throw new Error('Selection-only E2E inspection requires --list.')
}

export function resolveConfiguredE2EProject(lane, environment, rawArguments) {
  const project = resolveE2EProject(lane, environment.E2E_PROJECT)
  if (!hasNonEmptyValue(environment, 'TEST_WORKER_INDEX')) {
    validatePlaywrightCliArguments(
      lane,
      project,
      rawArguments,
      environment.E2E_SELECTION_ONLY === '1',
    )
  }
  return project
}

export function buildExactLiveTitleFilter(cases = LIVE_E2E_CASES) {
  if (cases.length === 0) throw new Error('At least one live E2E case is required.')
  const escapedTitles = cases.map(({ title }) => title.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
  return escapedTitles.length === 1 ? `${escapedTitles[0]}$` : `(?:${escapedTitles.join('|')})$`
}

export function attachmentSearchEnvironment(project, arguments_) {
  const specs = arguments_.filter((argument) => argument.startsWith('e2e/'))
  if (
    project === 'scripted-full' &&
    (specs.length === 0 || specs.includes('e2e/chat-attachments-display.spec.ts'))
  ) {
    return { DOCUMENT_READ_V2: 'true' }
  }
  return undefined
}

export const GATEWAY_MODEL_SPECS = Object.freeze([
  'e2e/gateway-models-routes.spec.ts',
  'e2e/gateway-models-lifecycle.spec.ts',
  'e2e/gateway-models-lease-write.spec.ts',
  'e2e/gateway-usage.spec.ts',
  'e2e/gateway-usage-private.spec.ts',
  'e2e/gateway-usage-builder.spec.ts',
  'e2e/gateway-usage-room.spec.ts',
])

export function gatewayModelBackendEnvironment(project, arguments_) {
  const specs = arguments_.filter((argument) => argument.startsWith('e2e/'))
  if (!specs.some((spec) => GATEWAY_MODEL_SPECS.includes(spec))) return undefined
  if (project !== 'scripted-full' || !specs.every((spec) => GATEWAY_MODEL_SPECS.includes(spec))) {
    throw new Error('Run gateway model fixtures separately in scripted-full.')
  }
  return {
    CREDENTIAL_HTTP_ALLOWED_HOSTS: '127.0.0.1',
    OUTBOUND_PRIVATE_ALLOWED_HOSTS: '127.0.0.1',
  }
}

export const INDEPENDENT_JOB_SPEC = 'e2e/independent-chat-jobs.spec.ts'

export function independentJobBackendEnvironment(project, arguments_) {
  const selections = arguments_.filter((argument) => argument.startsWith('e2e/'))
  if (!selections.includes(INDEPENDENT_JOB_SPEC)) return undefined
  if (project !== 'scripted-full' || selections.length !== 1) {
    throw new Error('Run the independent chat job spec alone in scripted-full.')
  }
  return {
    E2E_INDEPENDENT_JOBS_ENABLED: 'true',
    INDEPENDENT_CHAT_JOBS_ENABLED: 'true',
    CHAT_WORK_NOTIFICATIONS_ENABLED: 'true',
    CREDENTIAL_HTTP_ALLOWED_HOSTS: '127.0.0.1',
    OUTBOUND_PRIVATE_ALLOWED_HOSTS: '127.0.0.1',
  }
}

export function buildFrontendWebServerCommand(apiBaseURL, frontendPort) {
  const runtimeEnvironment = `NEXT_PUBLIC_API_BASE_URL=${apiBaseURL}`
  return `bun run prepare:assets && ${runtimeEnvironment} bun run next build --webpack && ${runtimeEnvironment} bun run next start --port ${frontendPort}`
}

export function buildBackendWebServerCommand(
  lane,
  skillEvaluationEnabled,
  corsOrigins,
  backendPort,
) {
  getLaneDefaultPorts(lane)
  const scriptedModelEnabled = lane === 'scripted' ? 'true' : 'false'
  return `E2E_SCRIPTED_MODEL_ENABLED=${scriptedModelEnabled} SKILL_EVALUATION_ENABLED=${skillEvaluationEnabled ? 'true' : 'false'} CORS_ALLOWED_ORIGINS=${corsOrigins} "\${MOLDY_GATE_PYTHON:-./.venv/bin/python}" -m uvicorn app.main:app --port ${backendPort}`
}

export function buildJobWorkerCommand(lane, runWorker = false) {
  getLaneDefaultPorts(lane)
  const scriptedModelEnabled = lane === 'scripted' ? 'true' : 'false'
  const types = runWorker ? ' --types conversation.run,conversation.run@v2,conversation.run@v3,conversation.run@v4,conversation.run@v5,conversation.room.run@v1,conversation.room.run@v2,conversation.room.run@v3,conversation.room.run@v4,conversation.room.run@v5,conversation.room.run@v6,conversation.room.run@v7,trigger.run,agent_api.run' : ''
  return `E2E_SCRIPTED_MODEL_ENABLED=${scriptedModelEnabled} "\${MOLDY_GATE_PYTHON:-./.venv/bin/python}" -m app.jobs.worker${types}`
}

export const JOB_WORKER_READY = /job worker \S+ started/

/**
 * @typedef {Readonly<{
 *   browserName: 'chromium'
 *   trace?: 'off'
 *   screenshot?: 'off'
 * }>} PlaywrightProjectUse
 */

/** @returns {PlaywrightProjectUse} */
export function buildPlaywrightProjectUse(project) {
  if (project === 'scripted-capture') return { browserName: 'chromium' }
  if (project === 'scripted-protected-webkit') return {browserName:'webkit',trace:'off',screenshot:'off'}
  return { browserName: 'chromium', trace: 'off', screenshot: 'off' }
}

export function getPlaywrightExecutionPolicy() {
  return { workers: 1, retries: 0 }
}

export function getPlaywrightWebServerTimeout() {
  return 300_000
}

export function validateCaptureTour(lane, project, environment) {
  if (!hasNonEmptyValue(environment, 'E2E_CAPTURE_TOUR')) return
  if (environment.E2E_CAPTURE_TOUR !== '1') {
    throw new Error('E2E_CAPTURE_TOUR=1 is the only supported capture tour opt-in.')
  }
  if (lane !== 'scripted' || project !== 'scripted-capture') {
    throw new Error('E2E_CAPTURE_TOUR is only valid for scripted-capture.')
  }
}

const protectedNames = 'ARTIFACT_REVISIONS COOKIE_SECURE CORS_ALLOWED_ORIGINS DEPLOYMENT_MODE DOCUMENT_READ_V2 DOCUMENT_RANGE_TOOLS DOCUMENT_PARSE_FORMATS E2E_BROWSER_WS E2E_PROTECTED_HTTPS NEXT_PUBLIC_API_BASE_URL NODE_EXTRA_CA_CERTS'.split(' ')

export function copySafeEnvironment(inheritedEnvironment, lane) {
  const environment = {}
  const allowedNames =
    lane === 'live'
      ? [...SAFE_ENVIRONMENT_NAMES, ...REQUIRED_LIVE_LLM_VARIABLES]
      : SAFE_ENVIRONMENT_NAMES
  for (const name of allowedNames) {
    if (hasNonEmptyValue(inheritedEnvironment, name)) environment[name] = inheritedEnvironment[name]
  }
  if (lane === 'scripted' && inheritedEnvironment.E2E_PROTECTED_HTTPS === '1') {
    for (const key of protectedNames) {
      if (hasNonEmptyValue(inheritedEnvironment, key)) environment[key] = inheritedEnvironment[key]
    }
  }
  if (inheritedEnvironment.E2E_PORTLESS === '1' && !inheritedEnvironment.E2E_PROTECTED_HTTPS) {
    const origin = environment.E2E_BASE_URL
    const root = environment.MOLDY_TEST_RUN_ROOT
    if (!root || !/^https:\/\/e2e-[a-f0-9]{24}\.moldy\.localhost:\d{5}$/.test(origin) ||
        origin !== environment.E2E_API_BASE_URL ||
        inheritedEnvironment.NODE_EXTRA_CA_CERTS !== path.join(root, 'tls/ca.crt')) {
      throw new Error('Expected an isolated Portless origin and run-specific CA.')
    }
    environment.E2E_PORTLESS = '1'
    environment.NODE_EXTRA_CA_CERTS = inheritedEnvironment.NODE_EXTRA_CA_CERTS
    environment.COOKIE_SECURE = 'true'
  }
  return environment
}

export function buildE2ELauncherEnvironment(lane, project, inheritedEnvironment) {
  const e2eProject = resolveE2EProject(lane, project)
  validateCaptureTour(lane, e2eProject, inheritedEnvironment)
  validateOrgAuthzOptIn(lane, e2eProject, inheritedEnvironment)
  const environment = {}
  for (const name of ['E2E_LOCAL_SLOT', 'E2E_DATABASE_SUFFIX']) {
    if (inheritedEnvironment[name] !== undefined) environment[name] = inheritedEnvironment[name]
  }
  for (const name of LAUNCHER_ENVIRONMENT_NAMES) {
    if (hasNonEmptyValue(inheritedEnvironment, name)) environment[name] = inheritedEnvironment[name]
  }
  if (lane === 'live') {
    Object.assign(environment, resolveLiveLlmEnvironment(inheritedEnvironment))
    const cap = inheritedEnvironment.E2E_LLM_MAX_CALLS ?? DEFAULT_LIVE_LLM_MAX_CALLS
    if (!/^[1-9][0-9]*$/.test(cap) || !Number.isSafeInteger(Number(cap))) {
      throw new Error('Invalid E2E_LLM_MAX_CALLS')
    }
    environment.E2E_LLM_MAX_CALLS = cap
    if (inheritedEnvironment.E2E_EGRESS_ALLOW_OWNED_LOOPBACK === '1') {
      environment.E2E_EGRESS_ALLOW_OWNED_LOOPBACK = '1'
    }
  }
  return environment
}
