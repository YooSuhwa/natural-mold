import { defineConfig, globalIgnores } from 'eslint/config'
import nextVitals from 'eslint-config-next/core-web-vitals'
import nextTs from 'eslint-config-next/typescript'
import prettier from 'eslint-config-prettier'

const eslintConfig = defineConfig([
  ...nextVitals,
  ...nextTs,
  {
    files: ['**/*.{ts,tsx,mts,cts}'],
    rules: {
      '@typescript-eslint/no-non-null-assertion': 'error',
      'no-restricted-syntax': [
        'error',
        ...[
          'ObjectExpression',
          'ArrayExpression',
          'CallExpression[callee.property.name=/^(map|filter|slice|flatMap)$/]',
        ].flatMap((value) =>
          [
            `CallExpression[callee.name="useAuiState"] > ArrowFunctionExpression > ${value}.body`,
            `CallExpression[callee.name="useAuiState"] > ArrowFunctionExpression > BlockStatement > ReturnStatement > ${value}`,
          ].map((selector) => ({
            selector,
            message: 'Return a stable value from the assistant-ui selector.',
          })),
        ),
      ],
    },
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
