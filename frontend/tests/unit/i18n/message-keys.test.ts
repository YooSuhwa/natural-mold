import { Linter } from 'eslint'

import { messageKeyRule } from '../../../scripts/intl-message-key-rule.mjs'

function lint(code: string) {
  return new Linter()
    .verify(code, {
      plugins: { moldy: { rules: { 'message-key': messageKeyRule } } },
      rules: { 'moldy/message-key': 'error' },
    })
    .map((issue) => issue.message)
}

describe('next-intl catalog keys', () => {
  it('checks a scoped translator, including an aliased import, without confusing shadowed calls or presence probes', () => {
    expect(
      lint(`
      import {useTranslations as translate} from 'next-intl'
      const t = translate('credentials.personalAccount')
      t('badge')
      t.rich('hint')
      t.has('optional')
      function other(t) { t('from another API') }
      t('missing')
    `),
    ).toEqual([
      'Correct the next-intl key "credentials.personalAccount.missing" or add it to en.json, ko.json.',
    ])
  })

  it('checks root keys on an awaited server translator and permits raw message objects', () => {
    expect(
      lint(`
      import {getTranslations} from 'next-intl/server'
      const t = await getTranslations()
      t.raw('credentials.personalAccount')
      t('credentials.personalAccount')
    `),
    ).toEqual([
      'Correct the next-intl key "credentials.personalAccount" or add it to en.json, ko.json.',
    ])
  })
})
