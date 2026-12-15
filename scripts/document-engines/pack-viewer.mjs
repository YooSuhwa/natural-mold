import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { createRequire } from 'node:module'
import {
  appendFileSync,
  cpSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'

export function inheritChartTextColor(source) {
  const rule = "color: inside ? '#FFFFFF' : (ov?.color ?? '#404040'),"
  if (source.split(rule).length !== 2) throw Error('Recheck GenOffice horizontal bar labels')
  return source.replace(rule, rule.replace('ov?.color', 'ov?.color ?? model.defaultTextColor'))
}

export function packViewer(viewer, path) {
  if (!['word', 'slides', 'chart'].includes(viewer)) throw Error('Unknown viewer')
  const repo = resolve(path)
  const revision = '347d901290cd7bd946ab7aadb4aeac8df9d862b1'
  const temp = mkdtempSync(join(tmpdir(), 'moldy-slides-'))
  const run = (cmd, args) => execFileSync(cmd, args, { cwd: temp, stdio: 'inherit' })
  try {
    run('git', [
      '-C',
      repo,
      'archive',
      revision,
      '-o',
      join(temp, 'src.tar'),
      viewer === 'chart'
        ? 'apps/sheets/src'
        : viewer === 'word'
          ? 'apps/docs/src'
          : 'apps/slides/src',
      'packages',
      'tsconfig.base.json',
      'LICENSE',
      'NOTICE',
    ])
    run('tar', ['-xf', 'src.tar'])
    if (viewer === 'chart') prepareChart(temp)
    if (viewer === 'slides') {
      const chart = join(temp, 'packages/pptx-render/src/build-chart.ts')
      writeFileSync(chart, inheritChartTextColor(readFileSync(chart, 'utf8')))
      appendFileSync(
        join(temp, 'NOTICE'),
        '\nMoldy changes: horizontal bar labels inherit the chart text color.\n',
      )
    }
    cpSync(new URL('slides', import.meta.url), join(temp, 'slides'), { recursive: true })
    run('npm', [
      'install',
      '--prefix',
      temp,
      '--ignore-scripts',
      '--no-audit',
      '--no-fund',
      'buffer@6.0.3',
      'base64-js@1.5.1',
      'ieee754@1.2.1',
    ])
    const scope = join(temp, 'node_modules/@genoffice')
    mkdirSync(scope)
    for (const key of readdirSync(join(temp, 'packages')))
      symlinkSync(join(temp, 'packages', key), join(scope, key))
    const { buildSync } = createRequire(join(repo, 'package.json'))('esbuild')
    const result = buildSync({
      absWorkingDir: temp,
      entryPoints: [
        viewer === 'chart'
          ? 'slides/chart.jsx'
          : viewer === 'word'
            ? 'slides/word.js'
            : 'slides/view.js',
      ],
      bundle: true,
      platform: 'browser',
      format: 'iife',
      minify: true,
      jsx: 'automatic',
      metafile: true,
      legalComments: 'inline',
      define: { 'import.meta.env.DEV': 'false', 'process.env.NODE_ENV': '"production"' },
      loader: { '.png': 'dataurl', '.woff2': 'dataurl', '.ttf': 'dataurl', '.svg': 'dataurl' },
      outfile: viewer + '.js',
      inject:
        viewer === 'word'
          ? ['./slides/buffer.js', './slides/word-settings.js']
          : ['./slides/buffer.js'],
      nodePaths: [join(repo, 'node_modules')],
      alias: {
        'node:fs': './slides/unavailable.js',
        'node:stream/promises': './slides/unavailable.js',
        'node:zlib': './slides/zlib.js',
        'node:crypto': './slides/crypto.js',
      },
    })
    const notices = new Set()
    for (const file of Object.keys(result.metafile.inputs)) {
      if (!file.includes('node_modules/')) continue
      const [pkg] = file.split('node_modules/').slice(-1)
      const name = pkg
        .split('/')
        .slice(0, pkg.startsWith('@') ? 2 : 1)
        .join('/')
      const dir = resolve(temp, file.slice(0, file.length - pkg.length), name)
      if (name === '@nodable/entities') {
        const notice = readFileSync(join(temp, 'slides/entities.LICENSE'))
        if (
          JSON.parse(readFileSync(join(dir, 'package.json'))).version !== '3.1.0' ||
          createHash('sha256').update(notice).digest('hex') !==
            '750cb3fb6362804957ef52caaf9b5c824015be44d494637330d7cd8834d31d40'
        )
          throw Error('Entities metadata changed')
        notices.add(name + '\n' + notice)
        continue
      }
      const license = [
        'LICENSE',
        'LICENSE.md',
        'LICENSE.txt',
        'LICENSE-MIT',
        'LICENSE.markdown',
        'LICENSE-MIT.txt',
      ]
        .map((key) => {
          try {
            return readFileSync(join(dir, key), 'utf8')
          } catch {
            return ''
          }
        })
        .find(Boolean)
      if (!license) throw Error('Missing license ' + dir)
      notices.add(name + '\n' + license)
    }
    writeFileSync(join(temp, 'THIRD-PARTY-NOTICES.txt'), [...notices].sort().join('\n\n'))
    writeFileSync(
      join(temp, 'package.json'),
      JSON.stringify({
        name: '@moldy/document-' + viewer,
        version: { chart: '0.14.625-3', slides: '0.14.625-3', word: '0.14.625-1' }[viewer],
        license: 'Apache-2.0',
        files: [viewer + '.js', 'NOTICE', 'THIRD-PARTY-NOTICES.txt'],
        upstream: revision,
      }),
    )
    const script = readFileSync(join(temp, viewer + '.js'))
    if (/<\/script/i.test(script.toString())) throw Error('Invalid script')
    console.log(createHash('sha256').update(script).digest('hex'))
    run('npm', ['pack', '--ignore-scripts', '--pack-destination', process.cwd()])
  } finally {
    rmSync(temp, { recursive: true })
  }
}

function prepareChart(temp) {
  const dir = join(temp, 'apps/sheets/src/renderer')
  const source = readFileSync(join(dir, 'WorkbookVisuals.tsx'), 'utf8')
  if (
    createHash('sha256').update(source).digest('hex') !==
    '69f3b541996bda982469929dc8ebedefb726e6a11280c3384d2f8939d686afae'
  )
    throw Error('Unexpected chart renderer')
  const modules = new Set([
    'react',
    '@genoffice/xlsx-gateway/domain/chart-visual',
    './chart-text-scale',
  ])
  const chart = source.replace(/^import [^;]*? from '([^']+)'$/gm, (declaration, name) =>
    modules.has(name) ? declaration : '',
  )
  const formats =
    "import { formatNumberForDisplay, numberTextToLocal } from '../../../../slides/chart-numbers.js'"
  writeFileSync(join(dir, 'ChartOnly.tsx'), [formats, chart].join('\n'))
}
