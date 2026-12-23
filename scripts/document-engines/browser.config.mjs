import path from 'node:path'

const root = process.env.DOC_VERIFY_ROOT
const reports = process.env.DOC_VERIFY_WORK
if (!root || !reports) throw new Error('Use verify-compose.sh with a separate test stack')

export default {
  testDir: path.join(root, 'frontend/e2e'),
  testMatch: '**/document-artifact-viewers.spec.ts',
  globalSetup: path.join(root, 'frontend/e2e/global-setup.mjs'),
  workers: 1,
  retries: 0,
  timeout: 180000,
  outputDir: path.join(reports, 'results'),
  reporter: [['list'], ['json', { outputFile: path.join(reports, 'report.json') }]],
  projects: [{ name: 'scripted-full', grepInvert: /@no-document-engines/ }],
  metadata: {
    requireEngines: true,
    hangulImport: true,
    hangulPdf: true,
    slides: true,
    word: true,
    sheetCharts: true,
    officePrint: true,
  },
  use: {
    baseURL: process.env.E2E_BASE_URL,
    storageState: process.env.E2E_AUTH_STATE_PATH,
    timezoneId: 'UTC',
  },
}
