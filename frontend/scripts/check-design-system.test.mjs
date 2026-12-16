import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { spawnSync } from 'node:child_process'

import { describe, expect, it } from 'vitest'

const cli = path.join(path.dirname(fileURLToPath(import.meta.url)), 'check-design-system.mjs')

describe('design system guard', () => {
  it('keeps readable foregrounds and opaque focus rings even inside shared primitives', () => {
    const root = mkdtempSync(path.join(os.tmpdir(), 'moldy-contrast-'))
    try {
      mkdirSync(path.join(root, 'src/components/ui'), { recursive: true })
      const file = path.join(root, 'src/components/ui/button.tsx')
      const scan = () =>
        spawnSync(process.execPath, [cli], {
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
      const run = () =>
        spawnSync(process.execPath, [cli], {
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
      mkdirSync(path.join(root, 'src/app'), { recursive: true })
      writeFileSync(
        path.join(root, 'src/app/page.tsx'),
        'export function Page() { return <div className="rounded-3xl shadow-lg bg-[#123456]" /> }\n',
      )

      const result = spawnSync(process.execPath, [cli], {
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

describe('JSX design contracts', () => {
  it('rejects icon-only native buttons even with a label, tooltip or conditional glyph', () => {
    const root = mkdtempSync(path.join(os.tmpdir(), 'moldy-jsx-'))
    try {
      mkdirSync(path.join(root, 'src'))
      const file = path.join(root, 'src/view.tsx')
      const scan = (source) => {
        writeFileSync(file, source)
        return spawnSync(process.execPath, [cli], { cwd: root, encoding: 'utf8' })
      }
      const bad = scan(`
        import { X as Dismiss, Loader } from 'lucide-react'
        const view = <>
          <button aria-label={close} onClick={() => close()}><XIcon /></button>
          <button title="Close"><Dismiss /></button>
          <button>{busy ? <Loader /> : <Dismiss />}</button>
          <button><svg><path /></svg></button>
          <button><span className="sr-only">Close</span><Dismiss /></button>
          <button>{' '}<span><Dismiss /></span></button>
          <button children={<Dismiss />} />
          <button>{show && <Dismiss />}</button>
          <button>{show ? <Dismiss /> : null}</button>
          <button aria-pressed={active}><Dismiss /></button>
          <button aria-pressed={active}>{show && <Dismiss />}</button>
          <button aria-pressed={active}>{active && <Dismiss />}</button>
          <button>{busy && <Loader />}{!busy && <Dismiss />}</button>
          <button><><Dismiss /><ChevronDownIcon /></></button>
        </>
      `)
      expect(bad.status).toBe(1)
      expect(bad.stderr.match(/\[raw-icon-button\]/g)).toHaveLength(14)
      expect(bad.stderr).toContain('src/view.tsx:4')
      const good = scan(`
        import { X } from 'lucide-react'
        const sample = '<button><X /></button>'
        const view = <>
          <IconButton label={close}><X /></IconButton>
          <button><X />{t('close')}</button>
          <button><X /> Close</button>
          <button>{busy ? <X /> : t('done')}</button>
          <button>{show && <X />}{t('done')}</button>
          <button><Label /></button>
          <button role="radio" aria-checked={selected}><X /></button>
          <button role={tabRole}><X /></button>
          <button aria-pressed={selected}>{selected ? <CheckIcon /> : null}</button>
          <button aria-pressed={color === active}>{color === active && <CheckIcon />}</button>
          <button><span><X />{label}</span></button>
          <button><><X /><span>{label}</span></></button>
          {/* <button><X /></button> */}
        </>
      `)
      expect(good.status, good.stderr).toBe(0)
    } finally {
      rmSync(root, { recursive: true, force: true })
    }
  })

  it('resolves icon namespace imports without guessing the content of unrelated components', async () => {
    const { findJsxDesignIssues } = await import('./check-design-system.mjs')
    const source = `
      import * as Glyphs from 'lucide-react'
      const view = <>
        <button><Glyphs.Archive /></button>
        <button><Account.Name /></button>
        <button><Glyphs.Archive />{label}</button>
      </>
    `
    expect(findJsxDesignIssues(source, 'src/view.tsx').map((issue) => issue.icon)).toEqual([
      'Glyphs.Archive',
    ])
  })

  it('flags a hand-built muted disclosure, keeping state styles and plain details available', async () => {
    const { findJsxDesignIssues } = await import('./check-design-system.mjs')
    const check = (classes) =>
      findJsxDesignIssues(
        `<details className="${classes}"><summary>{title}</summary></details>`,
        'src/view.tsx',
      ).map((issue) => issue.rule)
    expect(check('rounded-md border bg-muted/30 px-3')).toEqual(['muted-disclosure'])
    expect(check('bg-muted/40 p-2 border rounded-lg')).toEqual(['muted-disclosure'])
    expect(check('moldy-muted-panel')).toEqual([])
    expect(check('border rounded-lg [&[open]]:bg-muted/10')).toEqual([])
    expect(check('rounded-md border')).toEqual([])
    const dynamic = (args) =>
      findJsxDesignIssues(`<details className={cn(${args})} />`, 'src/view.tsx')
    expect(dynamic('"rounded-md", "bg-muted/30 border", className')).toHaveLength(1)
    expect(dynamic('"rounded-md border", open && "bg-muted/30"')).toHaveLength(0)
  })
})

it('limits a legacy exception to one unchanged button in its reviewed file', async () => {
  const { findJsxDesignIssues } = await import('./check-design-system.mjs')
  const filePath = 'src/view.tsx'
  const button = '<button aria-label={close}><XIcon /></button>'
  const [original] = findJsxDesignIssues(button, filePath)
  const scan = (source, path = filePath) => findJsxDesignIssues(source, path, [original])
  expect(scan(button)).toHaveLength(0)
  expect(scan(button, 'src/other.tsx')).toHaveLength(1)
  expect(scan(button.replace('close', 'clear'))).toHaveLength(1)
  expect(scan(`<>${button}${button}</>`)).toHaveLength(1)
  const multiline = button.replace('><', '>\n<')
  const [reviewed] = findJsxDesignIssues(multiline, filePath)
  expect(findJsxDesignIssues(multiline.replaceAll('\n', '\r\n'), filePath, [reviewed])).toEqual([])
})

it('retires stale icon exceptions instead of reserving space for a future regression', async () => {
  const { findJsxDesignIssues } = await import('./check-design-system.mjs')
  const { legacyIconButtons } = await import('./design/legacy-icon-buttons.mjs')
  for (const file of new Set(legacyIconButtons.map((entry) => entry.filePath))) {
    const source = readFileSync(path.resolve(path.dirname(cli), '..', file), 'utf8')
    const occurrences = new Set(findJsxDesignIssues(source, file).map((issue) => issue.digest))
    for (const { digest } of legacyIconButtons.filter((entry) => entry.filePath === file))
      expect(occurrences.delete(digest), 'Remove stale exception ' + file + ' ' + digest).toBe(true)
  }
})
