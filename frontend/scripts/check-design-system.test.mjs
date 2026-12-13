import { copyFileSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { spawnSync } from 'node:child_process'

import { describe, expect, it } from 'vitest'

const scriptsDir = path.dirname(fileURLToPath(import.meta.url))

describe('design system guard', () => {
  it('keeps readable foregrounds and opaque focus rings even inside shared primitives', () => {
    const root = mkdtempSync(path.join(os.tmpdir(), 'moldy-contrast-'))
    try {
      mkdirSync(path.join(root, 'scripts'), { recursive: true })
      mkdirSync(path.join(root, 'src/components/ui'), { recursive: true })
      copyFileSync(
        path.join(scriptsDir, 'check-design-system.mjs'),
        path.join(root, 'scripts/check-design-system.mjs'),
      )
      const file = path.join(root, 'src/components/ui/button.tsx')
      const scan = () =>
        spawnSync(process.execPath, ['scripts/check-design-system.mjs'], {
          cwd: root,
          encoding: 'utf8',
        })
      writeFileSync(
        file,
        'const classes = "bg-primary-strong text-primary-strong-foreground focus-visible:ring-ring hover:text-primary-strong-text"',
      )
      expect(scan().status).toBe(0)
      writeFileSync(
        file,
        'const classes = "hover:text-primary-strong focus-visible:ring-ring/50 dark:aria-invalid:ring-destructive/40"',
      )
      const result = scan()
      expect(result.status).toBe(1)
      expect(result.stderr).toContain('[primary-text-contrast]')
      expect(result.stderr.match(/\[focus-ring-contrast\]/g)).toHaveLength(2)
      for (const classes of [
        'bg-destructive/10 text-destructive',
        'text-destructive hover:bg-destructive/20',
      ]) {
        writeFileSync(file, 'const classes = "' + classes + '"')
        expect(scan().stderr).toContain('[danger-text-contrast]')
      }
      writeFileSync(file, 'const classes = "bg-status-danger-bg text-status-danger-text"')
      expect(scan().status).toBe(0)
    } finally {
      rmSync(root, { recursive: true, force: true })
    }
  })

  it('rejects off-scale tokens in primitives, regular pages and pending navigation routes', () => {
    const root = mkdtempSync(path.join(os.tmpdir(), 'moldy-ui-rules-'))
    try {
      mkdirSync(path.join(root, 'scripts'))
      copyFileSync(
        path.join(scriptsDir, 'check-design-system.mjs'),
        path.join(root, 'scripts/check-design-system.mjs'),
      )
      const run = () =>
        spawnSync(process.execPath, ['scripts/check-design-system.mjs'], {
          cwd: root,
          encoding: 'utf8',
        })
      const files = [
        'src/components/ui/new.tsx',
        'src/app/agents/new/page.tsx',
        'src/app/settings/page.tsx',
      ]
      for (const file of files) {
        mkdirSync(path.dirname(path.join(root, file)), { recursive: true })
        writeFileSync(
          path.join(root, file),
          'className="text-caption text-status-info-text shadow-raised bg-card rounded-md px-4 focus-visible:ring-2 focus-visible:ring-ring"',
        )
      }
      expect(run().status).toBe(0)
      const bad = [
        'text-[10px]',
        'rounded-[7px]',
        'rounded-4xl',
        'bg-[rgb(1,2,3)]',
        'text-white',
        'dark:bg-red-700',
        'shadow-sm',
        'shadow-[0_2px_3px_black]',
        'gap-[9px]',
        'focus-visible:ring-0',
        'text-5xl',
      ]
      for (const file of files)
        writeFileSync(path.join(root, file), 'className="' + bad.join(' ') + '"')
      const result = run()
      expect(result.status).toBe(1)
      for (const file of files) {
        const issues = result.stderr.split('\n').filter((line) => line.startsWith(file + ':'))
        expect(issues.length).toBeGreaterThanOrEqual(bad.length)
      }
    } finally {
      rmSync(root, { recursive: true, force: true })
    }
  })

  it('rejects unowned, expired or unbounded design exceptions', async () => {
    const { validateException } = await import('./check-design-system.mjs')
    const valid = {
      filePath: 'src/app/page.tsx',
      reason: 'chart label',
      owner: 'UI',
      expires: '2027-01-31',
      removeWhen: 'chart replaced',
    }
    const now = '2027-01-05'
    expect(() => validateException(valid, now)).not.toThrow()
    for (const bad of [
      { owner: '' },
      { expires: '2027-01-04' },
      { expires: '2027-02-31' },
      { filePath: 'src/**' },
      { reason: '' },
      { removeWhen: '' },
    ]) {
      expect(() => validateException({ ...valid, ...bad }, now)).toThrow()
    }
  })

  it('fails closed when a product surface introduces zero-tolerance utilities', () => {
    const root = mkdtempSync(path.join(os.tmpdir(), 'moldy-design-system-'))
    try {
      mkdirSync(path.join(root, 'scripts'), { recursive: true })
      mkdirSync(path.join(root, 'src/app'), { recursive: true })
      copyFileSync(
        path.join(scriptsDir, 'check-design-system.mjs'),
        path.join(root, 'scripts/check-design-system.mjs'),
      )
      writeFileSync(
        path.join(root, 'src/app/page.tsx'),
        'export function Page() { return <div className="rounded-3xl shadow-lg bg-[#123456]" /> }\n',
      )

      const result = spawnSync(process.execPath, ['scripts/check-design-system.mjs'], {
        cwd: root,
        encoding: 'utf8',
      })

      expect(result.status).toBe(1)
      expect(result.stderr).toContain('[large-radius-utility]')
      expect(result.stderr).toContain('[shadow-utility]')
      expect(result.stderr).toContain('[raw-hex-utility]')
    } finally {
      rmSync(root, { force: true, recursive: true })
    }
  })
})
