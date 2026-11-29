import { settingBlock } from '@/features/feature-settings/lib/setting-block'
import type { SettingLayer } from '@/lib/types/feature-settings'

const KEY = 'agents.async_subagents.user_started'
const NEEDED = 'agents.async_subagents'

function state(reason: string | null, blockedBy: SettingLayer | null) {
  return { key: KEY, reason, blocked_by: blockedBy }
}

describe('settingBlock', () => {
  it('has nothing to say about a setting with no reason', () => {
    for (const screen of ['company', 'organization', 'user', 'agent'] as const) {
      expect(settingBlock(state(null, null), screen)).toBeNull()
    }
  })

  it('does not treat a switch that is only off at the screen’s own layer as blocked', () => {
    expect(settingBlock(state('company_off', 'company'), 'company')).toBeNull()
    expect(settingBlock(state('organization_off', 'organization'), 'organization')).toBeNull()
    expect(settingBlock(state('company_off', 'company'), 'company', false)).toBeNull()
  })

  it('never blocks the user’s screen or the agent editor on the user’s own choice', () => {
    expect(settingBlock(state('user_off', 'user'), 'user')).toBeNull()
    expect(settingBlock(state('user_off', 'user'), 'agent')).toBeNull()
  })

  it('names the layer above that has the feature itself off', () => {
    const company = { kind: 'above', feature: KEY, layer: 'company' }
    const organization = { kind: 'above', feature: KEY, layer: 'organization' }
    expect(settingBlock(state('company_off', 'company'), 'organization')).toEqual(company)
    expect(settingBlock(state('company_off', 'company'), 'user')).toEqual(company)
    expect(settingBlock(state('company_off', 'company'), 'agent')).toEqual(company)
    expect(settingBlock(state('organization_off', 'organization'), 'user')).toEqual(organization)
    expect(settingBlock(state('organization_off', 'organization'), 'agent')).toEqual(organization)
  })

  it('tells a required feature on this screen from one a layer above has off', () => {
    const requires = `requires:${NEEDED}`
    expect(settingBlock(state(requires, 'company'), 'company')).toEqual({
      kind: 'here',
      feature: NEEDED,
    })
    expect(settingBlock(state(requires, 'organization'), 'organization')).toEqual({
      kind: 'here',
      feature: NEEDED,
    })
    expect(settingBlock(state(requires, 'company'), 'organization')).toEqual({
      kind: 'above',
      feature: NEEDED,
      layer: 'company',
    })
    expect(settingBlock(state(requires, 'organization'), 'user')).toEqual({
      kind: 'above',
      feature: NEEDED,
      layer: 'organization',
    })
  })

  it('asks for an administrator when the viewer cannot change this screen', () => {
    expect(
      settingBlock(state(`requires:${NEEDED}`, 'organization'), 'organization', false),
    ).toEqual({ kind: 'here_admin', feature: NEEDED, layer: 'organization' })
    // What a layer above has off is the same request either way.
    expect(settingBlock(state('company_off', 'company'), 'organization', false)).toEqual({
      kind: 'above',
      feature: KEY,
      layer: 'company',
    })
  })

  it('names the operator for a paused feature and for a paused required feature', () => {
    for (const screen of ['company', 'organization', 'user', 'agent'] as const) {
      expect(settingBlock(state('operator_stop', 'operator'), screen)).toEqual({
        kind: 'operator',
        feature: KEY,
      })
      expect(settingBlock(state(`requires:${NEEDED}`, 'operator'), screen)).toEqual({
        kind: 'operator',
        feature: NEEDED,
      })
    }
  })

  it('still names the required feature when the server does not say who has it off', () => {
    expect(settingBlock(state(`requires:${NEEDED}`, null), 'organization')).toEqual({
      kind: 'requires',
      feature: NEEDED,
    })
  })
})
