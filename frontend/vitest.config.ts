import { defineConfig } from 'vitest/config'
import path from 'path'

const maxWorkers = process.env.VITEST_MAX_WORKERS ?? '4'
const coverageDirectory = process.env.MOLDY_VITEST_COVERAGE_DIRECTORY ?? 'coverage'

if (
  process.env.MOLDY_VITEST_COVERAGE_DIRECTORY !== undefined &&
  !path.isAbsolute(coverageDirectory)
) {
  throw new Error('MOLDY_VITEST_COVERAGE_DIRECTORY must be an absolute path')
}

const exclude = ['e2e/**', 'e2e-demo/**', 'node_modules/**', '.next-verify/**']
const failsInVmContext = [
  'scripts/**/*.test.{mjs,ts}',
  'src/components/chat/artifacts/__tests__/artifact-preview.test.tsx',
  'src/lib/ag-ui/__tests__/widget-ui-parity.test.tsx',
  'src/lib/api/__tests__/document-session.test.ts',
  'src/lib/api/__tests__/slide-preview.test.ts',
  'src/lib/chat/__tests__/chat-route-replacement.test.ts',
  'src/lib/chat/mcp-apps/__tests__/renderer-integration.test.tsx',
  'tests/components/invite/invitation-accept.test.tsx',
  'tests/components/layout/org-switch-reset.test.tsx',
  'tests/unit/hooks/use-mobile.test.ts',
]

export default defineConfig({
  plugins: [
    {
      name: 'isolate-serial-vitest-files',
      configureVitest({ project, vitest }) {
        const { config } = project
        config.maxWorkers = vitest.config.maxWorkers
        if (config.pool === 'vmForks' && config.maxWorkers === 1) {
          config.pool = 'forks'
          config.isolate = true
        }
      },
    },
  ],
  test: {
    environment: 'jsdom',
    setupFiles: ['./tests/vm-globals.ts', './tests/setup.ts'],
    globals: true,
    css: false,
    testTimeout: 15_000,
    maxWorkers,
    vmMemoryLimit: '1GB',
    projects: [
      {
        extends: true,
        test: { name: 'vm', pool: 'vmForks', exclude: [...exclude, ...failsInVmContext] },
      },
      { extends: true, test: { name: 'forks', pool: 'forks', include: failsInVmContext } },
    ],
    coverage: {
      provider: 'v8',
      reporter: ['text', 'json-summary'],
      reportsDirectory: coverageDirectory,
      include: ['src/**/*.{ts,tsx}'],
      exclude: ['src/components/ui/**', 'src/app/layout.tsx', 'src/lib/types/**'],
    },
  },
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
})
