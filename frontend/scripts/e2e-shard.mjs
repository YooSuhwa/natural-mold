import { spawnSync } from 'node:child_process'
import { globSync, readFileSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const scripts = path.dirname(fileURLToPath(import.meta.url))
const secondsFile = 'e2e-spec-seconds.json'
const project = 'scripted-full'

export function readTests(report) {
  const tests = []
  function visit(suite, parents) {
    for (const spec of suite.specs ?? []) {
      for (const { results } of spec.tests) {
        tests.push({
          file: `e2e/${spec.file}`,
          name: [...parents, spec.title].join(' > '),
          ran: results.length > 0,
          seconds: results.reduce((sum, { duration }) => sum + duration, 0) / 1000,
        })
      }
    }
    for (const child of suite.suites ?? []) visit(child, [...parents, child.title])
  }
  for (const suite of report.suites) visit(suite, [`e2e/${suite.file}`])
  return tests
}

export function divide(files, seconds, count) {
  const known = Object.values(seconds).sort((a, b) => a - b)
  const usual = known[Math.floor(known.length / 2)] ?? 1
  const cost = (file) => seconds[file] ?? usual
  const shards = Array.from({ length: count }, () => ({ files: [], load: 0 }))
  for (const file of [...new Set(files)].sort((a, b) => cost(b) - cost(a) || (a < b ? -1 : 1))) {
    const shortest = shards.reduce((least, shard) => (shard.load < least.load ? shard : least))
    shortest.files.push(file)
    shortest.load += cost(file)
  }
  return shards.map((shard) => shard.files.sort())
}

function findDifferences(suite, ran) {
  const names = new Set(suite.map(({ name }) => name))
  const times = Map.groupBy(ran, ({ name }) => name)
  return [
    ...[...names].filter((name) => !times.has(name)).map((name) => `did not run: ${name}`),
    ...[...times].filter(([, runs]) => runs.length > 1).map(([name]) => `ran twice: ${name}`),
    ...[...times.keys()].filter((name) => !names.has(name)).map((name) => `unknown: ${name}`),
  ]
}

const totalSeconds = (tests) =>
  Math.round(tests.reduce((sum, { seconds }) => sum + seconds, 0) * 10) / 10

export function check(directory, suite) {
  const ran = []
  for (const file of globSync('**/results/execution.json', { cwd: directory }).sort()) {
    const tests = readTests(JSON.parse(readFileSync(path.join(directory, file), 'utf8')))
    console.log(`${file.split(path.sep)[0]}: ${tests.length} tests, ${totalSeconds(tests)} s`)
    ran.push(...tests.filter((test) => test.ran))
  }
  const seconds = [...Map.groupBy(ran, ({ file }) => file)]
    .map(([file, tests]) => [file, totalSeconds(tests)])
    .sort()
  const recorded = JSON.stringify(Object.fromEntries(seconds), null, 2)
  writeFileSync(path.join(directory, secondsFile), `${recorded}\n`)
  console.log(`::group::Seconds per spec file\n${recorded}\n::endgroup::`)

  const differences = findDifferences(suite, ran)
  for (const difference of differences) console.log(difference)
  console.log(`${ran.length} tests ran, and ${project} has ${suite.length}.`)
  return differences.length === 0
}

function listSuite() {
  const options = ['--workers=1', '--retries=0', '--reporter=json', '--list']
  const { status, stdout, stderr } = spawnSync(
    'bun',
    ['run', 'playwright', 'test', `--project=${project}`, ...options],
    {
      cwd: path.dirname(scripts),
      encoding: 'utf8',
      env: { ...process.env, E2E_PROJECT: project, E2E_SELECTION_ONLY: '1' },
      maxBuffer: Infinity,
    },
  )
  if (status !== 0) throw new Error(`Playwright could not list the tests of ${project}.\n${stderr}`)
  return readTests(JSON.parse(stdout))
}

function printShard(shard) {
  const [, number, count] = shard.match(/^(\d+)\/(\d+)$/) ?? []
  const files = listSuite().map(({ file }) => file)
  const seconds = JSON.parse(readFileSync(path.join(scripts, secondsFile), 'utf8'))
  const mine = count && divide(files, seconds, Number(count))[Number(number) - 1]
  if (!mine?.length) throw new Error(`There is no shard ${shard} of ${project}.`)
  console.log(mine.join('\n'))
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const [first, directory] = process.argv.slice(2)
  if (first !== '--check') printShard(first ?? '')
  else if (!check(directory, listSuite())) process.exitCode = 1
}
