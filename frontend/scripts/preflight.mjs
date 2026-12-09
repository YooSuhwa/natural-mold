import { spawnSync } from 'node:child_process'
import { existsSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { cwd, exit, version } from 'node:process'

const root = cwd()
const nodeVersionFile = new URL('../../.node-version', import.meta.url)
const requiredNodeVersion = readFileSync(nodeVersionFile, 'utf8').trim()

const requiredBunVersion = '1.4.5'
const bunVersion = spawnSync('bun', ['--version'], { encoding: 'utf8' }).stdout?.trim()

const checks = [
  {
    name: 'package-manager',
    ok: bunVersion === requiredBunVersion,
    message: `Expected Bun ${requiredBunVersion}, got ${bunVersion ?? 'no Bun executable'}.`,
  },
  {
    name: 'node-version',
    ok: version === `v${requiredNodeVersion}`,
    message: `Expected Node ${requiredNodeVersion} from ../.node-version, got ${version}.`,
  },
  {
    name: 'node-modules',
    ok: existsSync(join(root, 'node_modules')),
    message:
      'Missing frontend/node_modules. Run `bun install --frozen-lockfile` from the repository root.',
  },
  {
    name: 'rhwp-wasm',
    ok: existsSync(join(root, 'node_modules', '@rhwp', 'core', 'rhwp_bg.wasm')),
    message:
      'Missing node_modules/@rhwp/core/rhwp_bg.wasm. Reinstall dependencies before build/dev.',
  },
  {
    name: 'messages-ko',
    ok: existsSync(join(root, 'messages', 'ko.json')),
    message: 'Missing messages/ko.json.',
  },
  {
    name: 'messages-en',
    ok: existsSync(join(root, 'messages', 'en.json')),
    message: 'Missing messages/en.json.',
  },
]

let failed = false

for (const check of checks) {
  if (check.ok) {
    console.log(`ok ${check.name}`)
  } else {
    failed = true
    console.error(`fail ${check.name}: ${check.message}`)
  }
}

if (failed) exit(1)
