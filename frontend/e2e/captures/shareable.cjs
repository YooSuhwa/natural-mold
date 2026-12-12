const { readFileSync } = require('node:fs')
const path = require('node:path')

const backend = process.env.MOLDY_BACKEND_SOURCE_ROOT ?? path.resolve(__dirname, '../../../backend')
const examples = JSON.parse(readFileSync(path.join(backend, 'app/seed/e2e_examples.json'), 'utf8'))

const testCopy =
  /\b(?:e2e|hitl)(?=_|\b)|\bverify (?:user|(?:manual |chat |hitl )?agent)\b|Fix Hero (?:Subtitle|Title)|Reject Reason Placeholder|Reject Confirm|Empty State|Copy Label|Feedback (?:Up|Down)|Send Button|\bPlaceholder\b|\b(?:chat|agent|approvals|dashboard)\.[a-zA-Z]+\.[a-zA-Z]+/i

async function checkCapture(root) {
  const visible = await root.evaluate((element) => {
    const text = [element.innerText ?? element.textContent]
    const selector = 'input:not([type=password]), textarea'
    const fields = element.matches(selector) ? [element] : element.querySelectorAll(selector)
    for (const field of fields) {
      if (
        field.getClientRects().length &&
        field.checkVisibility({ opacityProperty: true, visibilityProperty: true })
      ) {
        text.push(field.value || field.placeholder)
      }
    }
    return text.join('\n')
  })
  const match = visible.match(testCopy)
  if (match) throw new Error('Unexpected text in screenshot: ' + match[0])
}

module.exports = { examples, checkCapture }
