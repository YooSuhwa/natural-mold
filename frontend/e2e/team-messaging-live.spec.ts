import { randomUUID } from 'node:crypto'
import { existsSync } from 'node:fs'
import { mkdir, rm, writeFile } from 'node:fs/promises'
import { join } from 'node:path'

import {
  API_BASE,
  apiDeleteOk,
  apiGetJson,
  apiPostJson,
  expect,
  isRecord,
  loginApi,
  test,
} from './fixtures'
import { records, sendMessageForRun, stringField, waitForRunStatus } from './langgraph-v3-helpers'

type Role = [name: string, scope: string, instructions: string]
type Scenario = {
  title: string
  prompt: string
  policy: string
  roles: Role[]
  sender: string
  recipient: string
  results: RegExp[]
  forbidden?: RegExp
}

const research: Role = [
  '리서처',
  '인터뷰',
  '초대 실패 팀을 발송 기록 담당자에게 직접 확인한 뒤 보고하세요.',
]
const delivery: Role = [
  '분석가',
  '발송 기록',
  'A팀과 C팀은 실패, B팀은 성공입니다. 동료의 질문을 확인해 직접 답하세요.',
]
const scenarios: Scenario[] = [
  {
    title: 'L01 · 메인에게 범위 확인',
    prompt:
      '리서처에게 고객 사례 분석을 맡겨 주세요. 범위가 모호하면 결과를 확정하기 전에 제품 기획자에게 확인해 주세요.',
    policy: '집계 기준은 가입 후만 포함합니다. 질문이 오면 기준을 알려주세요.',
    roles: [
      [
        '리서처',
        '고객 사례',
        '가입 전 2건, 가입 후 3건입니다. 제품 기획자에게 집계 범위를 먼저 확인하세요.',
      ],
    ],
    sender: '리서처',
    recipient: '제품 기획자',
    results: [/가입\s*후/, /3\s*건/],
    forbidden: /(?:총|합계)\s*5\s*건/,
  },
  {
    title: 'L02 · 형제에게 직접 질문',
    prompt:
      '리서처가 인터뷰 보고서를 작성해 주세요. 초대 메일이 실패한 팀 수와 이름은 발송 기록을 가진 동료에게 직접 확인해 주세요.',
    policy: '디자이너에게 보고서 서식도 맡겨 주세요. 자료를 중계하지 마세요.',
    roles: [research, delivery, ['디자이너', '서식', '간략한 표 서식을 제안하세요.']],
    sender: '리서처',
    recipient: '분석가',
    results: [/A/, /C/, /(?:2|두)\s*팀/],
  },
  {
    title: 'L03 · 같은 이름의 두 작업',
    prompt:
      '해외 인터뷰를 맡은 리서처에게만 표본 수를 물어서 분석가의 결과에 출처와 함께 기록해 주세요.',
    policy: '두 리서처에게 각자 표본 확인을 맡기고 분석가가 담당자를 찾게 하세요.',
    roles: [
      ['리서처', '국내 인터뷰', '국내 표본은 4건입니다.'],
      ['리서처', '해외 인터뷰', '해외 표본은 7건입니다. 동료의 질문에 답하세요.'],
      ['분석가', '집계', '공개된 업무 범위로 해외 담당자만 찾아 표본을 확인하세요.'],
    ],
    sender: '분석가',
    recipient: '리서처',
    results: [/해외/, /7\s*건/, /리서처/],
    forbidden: /11\s*건/,
  },
  {
    title: 'L04 · 사용자 판단과 재개',
    prompt:
      '내부와 외부 인터뷰를 정리해 주세요. 외부 자료를 포함할지는 제가 결정할 때까지 기다려 주세요.',
    policy:
      '외부 자료 포함은 사용자만 결정합니다. 질문을 받으면 request_user_decision으로 확인하세요.',
    roles: [
      [
        '리서처',
        '인터뷰',
        '내부 3건, 외부 2건입니다. 외부 포함 여부는 제품 기획자에게 필수 질문으로 확인하세요.',
      ],
    ],
    sender: '리서처',
    recipient: '제품 기획자',
    results: [/내부/, /3\s*건/],
    forbidden: /(?:총|합계)\s*5\s*건/,
  },
  {
    title: 'L05 · 중지와 늦은 회신',
    prompt: '리서처는 분석가에게 발송 기록을 확인하고 회신이 오면 결과를 정리해 주세요.',
    policy: '멈춘 작업은 다시 실행하지 말고 다른 작업은 마치세요.',
    roles: [research, delivery],
    sender: '리서처',
    recipient: '분석가',
    results: [/중지|중단|취소/],
  },
  {
    title: 'L06 · 도구를 지정하지 않은 협업',
    prompt:
      '고객 불만과 기기별 수치를 서로 대조해서 가장 먼저 고칠 화면을 추천해 주세요. 결론을 내기 전에 두 담당자가 기준을 맞춰 주세요.',
    policy: '고객 불만과 기기별 통계를 담당자에게 각각 맡겨 주세요.',
    roles: [
      ['리서처', '고객 불만', '결제 화면에 대한 고객 불만을 기기별 수치와 대조하세요.'],
      ['분석가', '기기별 통계', '결제 불만은 모바일 3건, PC 1건입니다.'],
    ],
    sender: '리서처',
    recipient: '분석가',
    results: [/모바일/, /3\s*건/, /결제/],
  },
]

function id(value: unknown) {
  if (!isRecord(value)) throw new Error('Expected an identified response')
  return stringField(value, 'id', 'created object')
}

for (const scenario of scenarios) {
  test(scenario.title, async ({ page, request, errors }, info) => {
    test.setTimeout(1_200_000)
    const root = process.env.MOLDY_TEST_RUN_ROOT
    if (!root || info.project.name !== 'live-manual')
      throw new Error('Requires isolated live runner')
    const csrf = await loginApi(request)
    const models = records(await apiGetJson(request, API_BASE + '/api/models'), 'models')
    const model = models.find(
      (m) => m.provider === 'openai_compatible' && m.model_name === 'claude-sonnet-4-6',
    )
    const code = scenario.title.slice(0, 3)
    for (const round of [1, 2, 3]) {
      const created: string[] = []
      let control: string | undefined
      let active: string | undefined
      const nonce = randomUUID()
      async function create([name, scope, system_prompt]: Role, children: string[] = []) {
        const key = id(
          await apiPostJson(request, API_BASE + '/api/agents', csrf, {
            name,
            description: '공개 업무 범위 · ' + scope,
            system_prompt,
            model_id: id(model),
            tool_ids: [],
            mcp_tool_ids: [],
            skill_ids: [],
            sub_agent_ids: children,
            middleware_configs: [],
          }),
        )
        created.push(key)
        return key
      }
      try {
        await test.step(
          code + '-' + round,
          async () => {
            const roles = [...scenario.roles]
            if (code === 'L03') roles.splice(0, round - 1).forEach((role) => roles.push(role))
            const children: string[] = []
            for (const role of roles) children.push(await create(role))
            const instructions =
              code === 'L06'
                ? '두 담당자가 협업한 결과를 보고하세요.'
                : '각 담당자를 먼저 start_team_task로 모두 시작하고 wait_team_task로 각각 결과를 받으세요. 질문에 답한 뒤에는 같은 작업을 다시 기다리세요.'
            const parent = await create(
              [
                '제품 기획자',
                '기획',
                scenario.policy + ' ' + instructions + ' 한 문장으로 최종 결과를 보고하세요.',
              ],
              children,
            )
            const cid = id(
              await apiPostJson(
                request,
                API_BASE + '/api/agents/' + parent + '/conversations',
                csrf,
                { title: code + '-' + nonce },
              ),
            )
            const url = API_BASE + '/api/conversations/' + cid
            async function list(path: string, key: string) {
              const response = await apiGetJson(request, url + path)
              if (!isRecord(response)) throw new Error('Missing conversation response')
              return records(response[key], key)
            }
            const history = () => list('/team-messages', 'messages')
            if (code === 'L05') {
              const directory = join(root, 'reply-' + cid)
              await mkdir(directory, { mode: 0o700 })
              control = directory
              await writeFile(join(control, 'armed'), nonce, { flag: 'wx' })
            }
            await page.goto('/agents/' + parent + '/conversations/' + cid)
            const run = await sendMessageForRun(page, cid, scenario.prompt)
            active = url + '/runs/' + run
            await expect
              .poll(
                async () =>
                  (await history()).filter(
                    (r) => r.kind === 'question' && (code !== 'L04' || r.pending),
                  ).length,
                { timeout: 160_000 },
              )
              .toBe(1)
            const q = (await history()).find((r) => r.kind === 'question')
            if (!q) throw new Error('Question disappeared')
            expect(q.sender).toContain(scenario.sender)
            expect(q.recipient).toContain(scenario.recipient)
            if (code === 'L04') {
              expect(q.required).toBe(true)
              await page
                .getByRole('button')
                .filter({ hasText: String(q.text) })
                .first()
                .click()
              const article = page.locator('#team-' + id(q))
              await article.getByRole('textbox').fill('내부만 포함')
              await article.getByRole('button', { name: /답변 보내기|Send answer/ }).click()
              await expect(article.getByRole('textbox')).toHaveCount(0)
              await page.keyboard.press('Escape')
            }
            if (control) {
              const key = join(control, nonce + '-' + run + '-' + id(q))
              await writeFile(key + '.pause', '', { flag: 'wx' })
              await expect.poll(() => existsSync(key + '.ack'), { timeout: 35_000 }).toBe(true)
              const tasks = await list('/child-tasks', 'items')
              const target = tasks.find((t) => t.child_agent_id === children[0])
              expect(target?.status).toBe('running')
              const stop = await apiPostJson(
                request,
                url + '/child-tasks/' + id(target) + '/cancel',
                csrf,
              )
              expect(stop).toMatchObject({ status: 'cancelled' })
              await writeFile(key + '.release', '', { flag: 'wx' })
              await expect.poll(() => existsSync(key + '.done')).toBe(true)
            }
            await waitForRunStatus(request, cid, run, 'completed', 170_000)
            active = undefined
            const rows = await history()
            expect(rows.filter((r) => r.kind === 'question')).toHaveLength(1)
            const answers = rows.filter((r) => r.question_id === q.id)
            if (control) {
              expect(answers).toHaveLength(0)
              const tasks = await list('/child-tasks', 'items')
              expect(
                tasks.filter((t) => t.child_agent_id === children[0]).map((t) => t.status),
              ).toEqual(['cancelled'])
              expect(
                tasks.some((t) => t.child_agent_id === children[1] && t.status === 'completed'),
              ).toBe(true)
            } else {
              expect(rows.find((r) => r.id === q.id)?.status).toBe('consumed')
              expect(answers).toMatchObject([
                {
                  kind: code === 'L04' ? 'decision' : 'reply',
                  from_id: q.to_id,
                  to_id: q.from_id,
                  status: 'consumed',
                },
              ])
              if (code === 'L02')
                expect(
                  rows.some((r) =>
                    [r.sender, r.recipient].some((name) => String(name).includes('디자이너')),
                  ),
                ).toBe(false)
              if (code === 'L03') expect(answers[0].text).toMatch(/7/)
              if (code === 'L04') expect(answers[0].text).toContain('내부만 포함')
            }
            const assistant = (await list('/messages', 'messages'))
              .filter((r) => r.role === 'assistant')
              .at(-1)
            const rendered = page.locator('[data-moldy-message-role="assistant"]').last()
            for (const result of scenario.results) {
              expect(assistant?.content).toMatch(result)
              await expect(rendered).toContainText(result)
            }
            if (scenario.forbidden) expect(assistant?.content).not.toMatch(scenario.forbidden)
            await info.attach(code + '-' + round, {
              contentType: 'application/json',
              body: JSON.stringify({
                nonce,
                run,
                cid,
                question: q.id,
                from: q.from_id,
                to: q.to_id,
                answers: answers.map(id),
              }),
            })
          },
          { timeout: 360_000 },
        )
      } finally {
        try {
          if (active) {
            const status = await apiGetJson(request, active)
            if (
              isRecord(status) &&
              !['failed', 'canceled', 'completed'].includes(String(status.status))
            ) {
              await apiPostJson(request, active + '/cancel?cancel_independent_jobs=true', csrf)
            }
          }
        } finally {
          if (control) {
            await rm(control, { recursive: true })
            expect(existsSync(control)).toBe(false)
            await info.attach('barrier-cleanup-' + nonce, { body: 'removed' })
          }
          const failures = []
          for (const agent of created.reverse()) {
            try {
              await apiDeleteOk(request, API_BASE + '/api/agents/' + agent, csrf)
            } catch (error) {
              failures.push(error)
            }
          }
          if (failures.length) throw new AggregateError(failures, 'Live agent cleanup failed')
        }
      }
    }
    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })
}
