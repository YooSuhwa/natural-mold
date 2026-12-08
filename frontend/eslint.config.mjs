import { defineConfig, globalIgnores } from 'eslint/config'
import nextVitals from 'eslint-config-next/core-web-vitals'
import nextTs from 'eslint-config-next/typescript'
import prettier from 'eslint-config-prettier'
import { messageKeyRule } from './scripts/intl-message-key-rule.mjs'

const eslintConfig = defineConfig([
  ...nextVitals,
  ...nextTs,
  {
    files: ['**/*.{ts,tsx,mts,cts}'],
    rules: {
      '@typescript-eslint/no-non-null-assertion': 'error',
    },
  },
  {
    files: ['src/**/*.{ts,tsx}'],
    plugins: { moldy: { rules: { 'message-key': messageKeyRule } } },
    rules: { 'moldy/message-key': 'error' },
  },
  // Override default ignores of eslint-config-next.
  globalIgnores([
    // Default ignores of eslint-config-next:
    '.next/**',
    'out/**',
    'build/**',
    'next-env.d.ts',
    // E2E tests (Playwright) and coverage
    'e2e/**',
    'e2e-demo/**',
    'playwright-report/**',
    'test-results/**',
    'coverage/**',
  ]),
  // Disable ESLint formatting rules that conflict with Prettier.
  prettier,
])

export default eslintConfig
