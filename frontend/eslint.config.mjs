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
  {
    files: ['src/**/*.{ts,tsx}'],
    plugins: { moldy: { rules: { 'message-key': messageKeyRule } } },
    rules: { 'moldy/message-key': 'error' },
  },
  {
    files: ['src/**/*.{jsx,tsx}'],
    rules: {
      'jsx-a11y/alt-text': 'error',
      'jsx-a11y/anchor-has-content': 'error',
      'jsx-a11y/anchor-is-valid': 'error',
      'jsx-a11y/aria-props': 'error',
      'jsx-a11y/aria-proptypes': 'error',
      'jsx-a11y/aria-role': 'error',
      'jsx-a11y/aria-unsupported-elements': 'error',
      'jsx-a11y/click-events-have-key-events': 'error',
      'jsx-a11y/control-has-associated-label': 'error',
      'jsx-a11y/interactive-supports-focus': 'error',
      'jsx-a11y/label-has-associated-control': 'error',
      'jsx-a11y/no-noninteractive-element-interactions': 'error',
      'jsx-a11y/no-static-element-interactions': 'error',
      'jsx-a11y/role-has-required-aria-props': 'error',
      'jsx-a11y/role-supports-aria-props': 'error',
    },
  },
  globalIgnores([
    '.next/**',
    'out/**',
    'build/**',
    'next-env.d.ts',
    'e2e/**',
    'e2e-demo/**',
    'playwright-report/**',
    'test-results/**',
    'coverage/**',
  ]),
  prettier,
])

export default eslintConfig
