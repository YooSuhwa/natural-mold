import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { ESLint } from 'eslint'
import { expect, it } from 'vitest'

const frontendRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')

it('rejects a control without a label in the one lint run', async () => {
  const eslint = new ESLint({ cwd: frontendRoot })
  const [result] = await eslint.lintText(
    'export function Fixture() { return <button type="button" /> }\n',
    { filePath: path.join(frontendRoot, 'src/fixture.tsx') },
  )

  expect(result.messages).toMatchObject([
    { ruleId: 'jsx-a11y/control-has-associated-label', severity: 2 },
  ])
}, 60_000)
