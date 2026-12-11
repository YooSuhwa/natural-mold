import { describe, expect, it } from 'vitest'

import { redactSensitiveRecord, redactSensitiveText } from '../sensitive-display'

describe('sensitive-display redaction', () => {
  it('redacts bearer tokens embedded in prose', () => {
    expect(redactSensitiveText('Authorization failed for Bearer eyJhbGciOi.secret')).toBe(
      'Authorization failed for Bearer <redacted>',
    )
  })

  it('keeps token usage metrics while redacting secret-like keys', () => {
    expect(
      redactSensitiveRecord({
        api_key: 'raw-secret-value',
        usage_metadata: { prompt_tokens: 12, total_tokens: 42 },
      }),
    ).toEqual({
      api_key: '<redacted>',
      usage_metadata: { prompt_tokens: 12, total_tokens: 42 },
    })
  })
})

it('masks sensitive headers and camelCase keys while preserving unrelated labels and usage', () => {
  expect(
    redactSensitiveRecord({
      authorization: 'fixture',
      Cookie: 'fixture',
      proxyCredential: 'fixture',
      passwd: 'fixture',
      sessionToken: 'fixture',
      my_secretary: 'name',
      token_count: 12,
    }),
  ).toEqual({
    authorization: '<redacted>',
    Cookie: '<redacted>',
    proxyCredential: '<redacted>',
    passwd: '<redacted>',
    sessionToken: '<redacted>',
    my_secretary: 'name',
    token_count: 12,
  })
  expect(redactSensitiveText('my_secretary=name xApiKey=fixture')).toBe(
    'my_secretary=name xApiKey=<redacted>',
  )
})

it('masks serialized header values without masking their names', () => {
  expect(redactSensitiveRecord({ headers: [{ name: 'Authorization', value: 'fixture' }] })).toEqual(
    { headers: [{ name: 'Authorization', value: '<redacted>' }] },
  )
  expect(redactSensitiveText('Authorization: Bearer fixture')).toBe(
    'Authorization: Bearer <redacted>',
  )
})

it('keeps the connection requirement owner flags so owner copy can be chosen (1-A20)', () => {
  const connection = {
    reason: 'owner_repair',
    connect: {
      kind: 'notify_owner',
      credential_id: null,
      owner_notified: false,
      owner_has_credential: true,
    },
  }
  expect(redactSensitiveRecord({ items: [{ resource_name: 'Slack', connection }] })).toEqual({
    items: [{ resource_name: 'Slack', connection }],
  })
  // Other credential-named keys stay masked.
  expect(redactSensitiveRecord({ owner_credential: 'fixture' })).toEqual({
    owner_credential: '<redacted>',
  })
})
