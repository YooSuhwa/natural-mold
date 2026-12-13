import { examples } from './captures/shareable.cjs'

const legacyUserNames = new Set([
  'E2E User',
  'Isolated E2E User',
  'Verify User',
  'E2E Research',
  'Rooms baseline',
])
const configuredName = (process.env.E2E_USER_NAME ?? process.env.E2E_NAME)?.trim()

export const E2E_USER_NAME =
  configuredName && !legacyUserNames.has(configuredName)
    ? configuredName
    : examples[process.env.E2E_FIXTURE_LOCALE === 'en' ? 'en' : 'ko'].user
