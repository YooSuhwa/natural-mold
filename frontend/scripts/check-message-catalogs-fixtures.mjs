import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtemp, mkdir, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

const cli = fileURLToPath(new URL('./check-message-catalogs.mjs', import.meta.url))
const nested = { chat: { stop: '중지' } }
const prototypeKey = JSON.parse('{"__proto__":{"stop":"Stop"}}')
const invalidJson = Symbol('invalid JSON')
const examples = (items) => ({ agent: { new: { examples: { items } } } })
const validExample = { emoji: '🌱', label: 'Title', text: 'A prompt' }
const cases = [
  [
    'a complete first sentence can contain placeholders',
    { error: '{name} 연결이 끊겼어요. 다시 연결해 주세요.' },
    { error: '{name} was disconnected. Please reconnect' },
    /error.*punctuation/,
  ],
  [
    'headings and buttons are not prose',
    { title: '보고서. 검토하고 게시해요.', nextButton: '저장했어요. 다음으로 이동해요.' },
    { title: 'Reports. Review and publish', nextButton: 'Saved. Go to next step' },
  ],
  [
    'sentence in a prose field needs an ending',
    { description: '보고서를 다시 열 수 있어요.' },
    { description: 'You can open the report again' },
    /description.*punctuation/,
  ],
  [
    'unchanged Korean sentence in the English catalog',
    { body: '잠시 후 다시 시도해 주세요.' },
    { body: '잠시 후 다시 시도해 주세요.' },
    /en\.json: body.*untranslated/,
  ],
  [
    'Korean language names and short headings are valid labels',
    { language: '한국어', title: '변경 사항을 저장해요.', note: '“공유”를 찾아요.' },
    { language: '한국어', title: 'Save changes to your account', note: 'Look for “공유”.' },
  ],
  [
    'English follow-up sentence needs a stop',
    { reason: '도구를 실행하지 못했어요. 잠시 후 다시 실행해 주세요.' },
    { reason: 'The tool could not run. Run it again in a moment' },
    /en\.json: reason.*punctuation/,
  ],
  [
    'complete English follow-up and non-prose labels',
    { body: '연결이 끊겼어요. 다시 시도할까요?', action: '다시 연결', hint: '기록. 내보내기' },
    { body: 'Disconnected. Would you like to retry?', action: 'Connect again', hint: 'History. Export as CSV' },
  ],
  [
    'ignore decimal numbers, addresses, abbreviations and ICU control syntax',
    { count: '버전 1.2예요.', url: '주소예요.', choice: '{n}개예요.', label: '예시예요.' },
    { count: 'Version 1.2', url: 'Visit example.org', choice: '{n, plural, one {One. Try again} other {# others}}', label: 'e.g. Select a file' },
  ],
  [
    'mixed Korean dialog instructions across fields',
    { title: '키 등록', body: '키를 선택해 주세요.', description: '변경 사항은 다음부터 적용됩니다.' },
    { title: 'Add key', body: 'Select a key.', description: 'Changes apply next time.' },
    /ko\.json: description.*speech level/,
  ],
  [
    'matching dialog copy and separate contexts',
    { title: '키 등록', body: '키를 선택해 주세요.', description: '다음부터 적용돼요.', audit: { message: '저장되었습니다.' } },
    { title: 'Add key', body: 'Select a key.', description: 'Applies next time.', audit: { message: 'Saved.' } },
  ],
  [
    'different declarative endings within a single dialog field',
    { title: '변경', body: '저장했어요. 다음부터 적용됩니다.' },
    { title: 'Changes', body: 'Saved. Applies next time.' },
    /body.*speech level/,
  ],
  [
    'a question heading and an imperative are not conflicting statements',
    { confirmDialog: { title: '삭제할까요?', description: '되돌릴 수 없습니다. 다시 확인하세요.' } },
    { confirmDialog: { title: 'Delete?', description: 'This cannot be undone. Check again.' } },
  ],
  ['empty state key as text', { emptyState: '대화를 시작해 보세요.' }, { emptyState: 'Empty State' }, /emptyState.*unfinished/],
  ['label key as text', { intervalLabel: '실행 간격' }, { intervalLabel: 'Interval Label' }, /intervalLabel.*unfinished/],
  ['valid action text', { newConversation: '새 대화' }, { newConversation: 'New conversation' }],
  ['unfinished hint', { placeholder: '검색' }, { placeholder: 'Placeholder' }, /placeholder.*unfinished/],
  ['humanized key', { rejectReasonPlaceholder: '이유' }, { rejectReasonPlaceholder: 'Reject Reason Placeholder' }, /rejectReasonPlaceholder.*unfinished/],
  ['valid hint', { searchPlaceholder: '검색' }, { searchPlaceholder: 'Search tools' }],
  ['literal word in text', { hint: '예시' }, { hint: 'Insert a placeholder' }],
  ['missing argument',{line:'{name}'},{line:'No name'},/line.*arguments/],
  ['wrong argument type',{line:'{date, date}'},{line:'{date}'},/line.*arguments/],
  ['malformed argument',{line:'{name}'},{line:'{name'},/line.*ICU/],
  ['localized plural',{line:'{n}개'},{line:'{n, plural, one {# item} other {# items}}'}],
  ['nested argument',{line:'{n, plural, other {{name}}}'},{line:'{n, plural, other {Items}}'},/line.*arguments/],
  ['localized example prompts', examples([validExample]), examples([])],
  ['invalid raw field', examples([{ ...validExample, text: 5 }]), examples([]), /items\[0\]\.text/],
  ['raw field must stay an array', examples('Text'), examples([]), /ko\.json: .*items/],
  ['valid translations', { title: '제목', ...nested }, { chat: { stop: 'Stop' }, title: 'Title' }],
  ['missing English leaf', nested, { chat: {} }, /en\.json: chat\.stop/],
  ['missing Korean leaf', { chat: {} }, nested, /ko\.json: chat\.stop/],
  ['incompatible nodes', { chat: 'Chat' }, nested, /chat.*differ in type/],
  ['root array', [], [], /messages\/(ko|en)\.json/],
  ['null root', null, {}, /ko\.json/],
  ['scalar root', {}, 'Title', /en\.json/],
  ['prototype keys', prototypeKey, prototypeKey],
  ['missing prototype key', {}, { toString: 'Title' }, /ko\.json: toString/],
  ['nested prototype key', prototypeKey, {}, /en\.json: __proto__\.stop/],
  ['path collision', { 'a.b': 'A' }, { a: { b: 'B' } }, /en\.json: \["a\.b"\] is missing/],
  ['missing input', {}, undefined, /en\.json/],
  ['malformed input', invalidJson, {}, /ko\.json/],
  ...[[], 1, true, null].map((value) => [
    'invalid leaf ' + JSON.stringify(value),
    { chat: { stop: value } },
    { chat: { stop: value } },
    /messages\/(ko|en)\.json: chat\.stop/,
  ]),
]

for (const [name, ko, en, error] of cases) {
  test(name, async (t) => {
    const cwd = await mkdtemp(path.join(tmpdir(), 'moldy-messages-'))
    t.after(() => rm(cwd, { recursive: true, force: true }))
    await mkdir(path.join(cwd, 'messages'))
    for (const [locale, data] of Object.entries({ ko, en })) {
      if (data !== undefined) {
        const content = data === invalidJson ? '{' : JSON.stringify(data)
        await writeFile(path.join(cwd, 'messages', locale + '.json'), content)
      }
    }
    const result = spawnSync(process.execPath, [cli], { cwd, encoding: 'utf8' })
    assert.equal(result.status, error ? 1 : 0, result.stderr)
    if (error) assert.match(result.stderr, error)
  })
}
