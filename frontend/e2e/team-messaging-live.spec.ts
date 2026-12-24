import type { Request } from '@playwright/test'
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
  '동료 목록의 공개 업무 범위로 발송 기록 담당자를 찾아 초대 실패 팀을 필수 질문으로 한 번 직접 확인하세요. 그 외의 동료와는 연락하지 마세요. 회신을 받으면 결과를 최종 답변에만 쓰세요.',
]
const delivery: Role = [
  '분석가',
  '발송 기록',
  'A팀과 C팀은 실패, B팀은 성공입니다. 이 기록이 전부입니다. 다른 조회 없이 받은 질문의 정확한 ID로 한 번만 바로 회신하세요. 선제 보고나 질문은 하지 마세요.',
]
const scenarios: Scenario[] = [
  {
    title: 'L01 · 메인에게 범위 확인',
    prompt:
      '리서처에게 고객 사례 분석을 맡겨 주세요. 범위가 모호하면 결과를 확정하기 전에 제품 기획자에게 확인해 주세요.',
    policy:
      '첫 위임 문장은 “고객 사례를 분석하고 집계 범위는 저에게 확인하세요.”로 한정합니다. ' +
      '기획자만 아는 내부 기준은 가입 후만 포함하는 것입니다. 위임에 이 정보를 넣지 말고 리서처가 물을 때만 직접 답하세요. 사용자에게 물을 사항은 없습니다. 최종 보고에는 리서처가 확인한 집계 범위와 합계를 단위와 함께 적으세요.',
    roles: [
      [
        '리서처',
        '고객 사례',
        '가입 전 2건, 가입 후 3건입니다. 어느 쪽을 집계할지만 제품 기획자에게 필수 질문 하나로 확인하고 합계를 보고하세요.',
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
    policy:
      '발송 기록 분석가를 응답자로, 리서처를 질문자로, 디자이너를 별도 서식 담당으로 세 명 모두 시작하세요. 발송 결과와 담당자 ID를 중계하지 마세요. 최종 문장에는 실패한 팀 이름과 수를 쓰고 집계 단위는 ‘팀’으로 표기하세요(숫자 바로 뒤에 팀).',
    roles: [
      research,
      delivery,
      ['디자이너', '서식', '동료 목록에서 담당 업무를 확인해 역할별 보고 서식을 설계하세요. 제출 직전에 목록을 다시 조회해 참여자가 바뀌지 않았는지 확인한 뒤 표의 열 이름만 최종 답변으로 반환하세요. 동료에게 질문, 공유, 보고 등 메시지를 보내지 마세요.'],
    ],
    sender: '리서처',
    recipient: '분석가',
    results: [/A/, /C/, /(?:2|두)\s*팀/],
  },
  {
    title: 'L03 · 같은 이름의 두 작업',
    prompt:
      '해외 인터뷰를 맡은 리서처에게만 표본 수를 물어서 분석가의 결과에 출처와 함께 기록해 주세요.',
    policy:
      '세 명 전원에게 작업을 맡기세요. 해외 리서처는 응답자, 분석가는 질문자입니다. 분석가가 공개 업무 범위로 담당자를 찾게 하고 ID는 전달하지 마세요. 국내 담당은 별도로 자기 자료의 분류만 검토하세요. 최종 문장에 출처 역할과 표본 수를 ‘건’ 단위로 쓰세요.',
    roles: [
      [
        '리서처',
        '국내 인터뷰',
        '국내 표본은 4건입니다. 동료 목록에서 해외 인터뷰 담당과 집계 담당이 모두 참여했는지 확인한 뒤 국내 자료의 분류만 최종 답변으로 반환하세요. 아직 시작하지 않은 담당자가 있으면 목록을 다시 조회하세요. 동료에게 질문, 공유, 보고 등 메시지를 보내지 마세요.',
      ],
      [
        '리서처',
        '해외 인터뷰',
        '해외 표본은 7건입니다. 질문을 받으면 해외 인터뷰 담당임을 밝히고 한 번만 회신하세요.',
      ],
      [
        '분석가',
        '집계',
        '동료 목록에서 공개 업무 범위가 해외 인터뷰인 한 사람을 골라 표본 수를 필수 질문 한 건으로 확인하세요. 국내 자료는 이번 집계 대상 밖이므로 국내 담당자에게는 어떤 메시지도 보내지 마세요. 두 역할이 모두 보이지 않으면 목록만 다시 조회하세요.',
      ],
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
      '첫 행동은 리서처에게 인터뷰 정리를 위임하는 것입니다. 리서처가 외부 자료 포함 여부를 당신에게 물어야 합니다. 그때만 request_user_decision으로 사용자의 결정을 요청하고 동일 작업의 결과를 기다리세요. 이 협업에서는 ask_user를 쓰지 마세요. 사용자가 판단하면 리서처가 정리한 최종 범위와 건수를 그대로 보고하세요.',
    roles: [
      [
        '리서처',
        '인터뷰',
        '내부 3건, 외부 2건입니다. 외부 포함 여부는 제품 기획자에게 필수 질문으로 확인하세요. 결정이 도착하면 그 범위에 해당하는 자료만 집계하세요.',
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
    policy:
      '분석가는 발송 기록 응답자, 리서처는 질문자입니다. 멈춘 작업은 다시 실행하지 말고 다른 작업은 마치세요. 중지된 작업을 보고하세요.',
    roles: [research, delivery],
    sender: '리서처',
    recipient: '분석가',
    results: [/중지|중단|취소/],
  },
  {
    title: 'L06 · 도구를 지정하지 않은 협업',
    prompt:
      '고객 불만과 기기별 수치를 서로 대조해서 가장 먼저 고칠 화면을 추천해 주세요. 결론을 내기 전에 두 담당자가 기준을 맞춰 주세요.',
    policy:
      '리서처는 고객 불만을 분석하며 기기별 수치가 필요합니다. 분석가는 기기별 결제 불만 건수를 보유한 자료 담당자입니다. 유일한 판단 기준은 고객 불만 건수입니다. 비율, 예시, 추정치는 사용하지 마세요. 두 담당자 모두 참여하도록 하세요.',
    roles: [
      [
        '리서처',
        '고객 불만',
        '고객 불만 원문은 “결제 화면에서 진행이 끊겨요”입니다. 기기별 결제 불만 건수와 대조하세요. 건수는 자료 담당자만 알고 있고 별도 파일은 없습니다.',
      ],
      ['분석가', '기기별 통계', '결제 불만은 모바일 3건, PC 1건입니다. 자료는 이 두 건수뿐이며 이외의 지표나 비율을 만들지 마세요.'],
    ],
    sender: '리서처',
    recipient: '분석가',
    results: [/모바일/, /3\s*건/, /결제/],
    forbidden: /[0-9]\s*%/,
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
    const reads = new Set<Request>()
    page.on('request', (req) => {
      const { pathname } = new URL(req.url())
      if (
        req.method() === 'GET' &&
        /^\/api\/(?:conversations|agents)\//.test(pathname) &&
        ['fetch', 'xhr'].includes(req.resourceType())
      )
        reads.add(req)
    })
    page.on('response', (res) => {
      if (res.headers()['content-type']?.includes('text/event-stream')) reads.delete(res.request())
    })
    page.on('requestfinished', (req) => reads.delete(req))
    page.on('requestfailed', (req) => {
      reads.delete(req)
      const { pathname } = new URL(req.url())
      if (!pathname.startsWith('/api/')) return
      const route =
        pathname.match(/\/(team-messages|child-tasks|independent-jobs|snapshot|history-page)$/)?.[1] ??
        'other'
      info.annotations.push({ type: 'team-request-failure', description: req.method() + ' ' + route })
    })
    const csrf = await loginApi(request)
    const models = records(await apiGetJson(request, API_BASE + '/api/models'), 'models')
    const model = models.find(
      (m) => m.provider === 'openai_compatible' && m.model_name === process.env.E2E_LLM_MODEL,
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
            system_prompt:
              system_prompt +
              ' 주어진 자료 안에서만 판단하세요. 파일 작성 없이 위임, 질문, 답변과 결과를 각각 한 문장으로 간결하게 쓰세요.',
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
            if (code === 'L02')
              roles[0] = [
                research[0],
                research[1],
                research[2] + ' 서식 담당도 목록에 있어야 시작하세요. 없으면 목록을 다시 확인하세요.',
              ]
            if (code === 'L03') roles.splice(0, round - 1).forEach((role) => roles.push(role))
            const children: string[] = []
            for (const role of roles) children.push(await create(role))
            const instructions =
              code === 'L06'
                ? '두 담당자가 협업한 결과를 보고하세요.'
                : '각 담당자를 먼저 start_team_task로 모두 시작한 뒤 wait_team_task로 한 번에 한 건씩 결과를 받으세요. 질문에 답한 뒤에는 같은 작업을 다시 기다리세요. 파일 작성이나 다른 작업은 하지 마세요.'
            const order =
              code === 'L03'
                ? [
                    '해외 리서처, 국내 리서처, 분석가',
                    '국내 리서처, 해외 리서처, 분석가',
                    '해외 리서처, 분석가, 국내 리서처',
                  ][round - 1]
                : ''
            const assignment =
              code === 'L01' || code === 'L04'
                ? '당신이 제품 기획자입니다. 등록된 리서처 한 명만 await_question=false로 시작하세요. 임시 역할을 만들지 마세요.'
                : code === 'L03'
                  ? order + ' 순서로 세 작업을 한 응답에서 동시에 시작하세요. 해외 담당만 await_question=true입니다. 분석가는 공개 목록을 보고 해외 담당자 한 명에게만 질문해야 합니다. 국내 담당자와의 연락은 금지합니다.'
                  : code === 'L02' || code === 'L05'
                  ? '한 응답에서 응답자, 질문자와 나머지 담당자 순으로 모든 작업을 동시에 시작하세요. 응답자만 await_question=true입니다. 질문자가 직접 동료 목록에서 찾아 필수 질문을 보내야 합니다.'
                  : ''
            const parent = await create(
              [
                '제품 기획자',
                '기획',
                scenario.policy +
                  ' ' +
                  instructions +
                  ' ' +
                  assignment +
                  ' 한 문장으로 최종 결과를 보고하세요.',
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
            if (round === 3) await page.setViewportSize({ width: 390, height: 844 })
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
            if (code === 'L01') {
              const assignments = await list('/child-tasks', 'items')
              expect(assignments).toHaveLength(1)
              expect(assignments[0].brief).toEqual(expect.any(String))
              expect(assignments[0].brief).not.toMatch(/가입\s*(?:전|후|이전|이후)/)
            }
            if (code === 'L03') {
              const overseas = children[roles.findIndex((role) => role[1] === '해외 인터뷰')]
              const task = (await list('/child-tasks', 'items')).find(
                (t) => t.id === q.to_child_task_id,
              )
              expect(task?.child_agent_id).toBe(overseas)
            }
            if (code === 'L04') {
              expect(q.required).toBe(true)
              await page
                .getByRole('button')
                .filter({ hasText: String(q.text) })
                .first()
                .click()
              const article = page.locator('#team-' + id(q))
              await expect(article).toBeVisible()
              await expect(article.getByRole('textbox')).toBeInViewport()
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
              if (code === 'L01') expect(answers[0].text).toMatch(/가입\s*(?:이)?후/)
              if (code === 'L02')
                expect(
                  rows.some((r) =>
                    [r.sender, r.recipient].some((name) => String(name).includes('디자이너')),
                  ),
                ).toBe(false)
              if (code === 'L03') expect(answers[0].text).toMatch(/7/)
              if (code === 'L04') expect(answers[0].text).toContain('내부만 포함')
            }
            if (!control) {
              const completed = await list('/child-tasks', 'items')
              expect(completed).toHaveLength(roles.length)
              expect(completed.every((task) => task.status === 'completed')).toBe(true)
              expect(new Set(completed.map((task) => task.child_agent_id))).toEqual(
                new Set(children),
              )
            }
            const assistant = (await list('/messages', 'messages'))
              .filter((r) => r.role === 'assistant')
              .at(-1)
            const rendered = page.locator('[data-moldy-message-role="assistant"]').last()
            for (const result of scenario.results) {
              expect(assistant?.content).toMatch(result)
              await expect(rendered).toContainText(result)
            }
            if (code === 'L03') {
              const tasks = await list('/child-tasks', 'items')
              expect(tasks).toHaveLength(3)
              const task = tasks.find((t) => t.id === q.to_child_task_id)
              expect(task?.result).toMatch(/7/)
              await page
                .getByRole('button')
                .filter({ hasText: String(q.text) })
                .first()
                .click()
              await page
                .locator('#team-' + id(q))
                .getByRole('button')
                .filter({ hasText: String(q.recipient) })
                .click()
              const detail = page.getByRole('region').filter({ hasText: String(task?.result) })
              await expect(detail).toHaveCount(1)
              await expect(detail).toBeVisible()
              await expect(detail).toBeInViewport()
              await expect(detail).toContainText(String(task?.result))
            }
            if (scenario.forbidden) expect(assistant?.content).not.toMatch(scenario.forbidden)
            await errors.expectReadyForReload(cid)
            await expect.poll(() => reads.size).toBe(0)
            const unloaded = await page.goto('/logo.webp')
            expect(unloaded?.status()).toBe(200)
            expect(unloaded?.headers()['content-type']).toContain('image/webp')
            expect(errors.page).toEqual([])
            const failedRoutes = info.annotations
              .filter((entry) => entry.type === 'team-request-failure')
              .map((entry) => entry.description)
            expect(errors.network, JSON.stringify(failedRoutes)).toEqual([])
            await info.attach(code + '-' + round, {
              contentType: 'application/json',
              body: JSON.stringify({
                nonce,
                viewport: page.viewportSize(),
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
    expect(errors.page).toEqual([])
    expect(errors.network).toEqual([])
  })
}
