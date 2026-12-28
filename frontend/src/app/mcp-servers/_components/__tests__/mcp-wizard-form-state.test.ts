import { describe, expect, it } from 'vitest'

import {
  buildMcpProbePayload,
  buildMcpRegistryPayload,
  buildMcpServerPayload,
  createInitialMcpWizardState,
  createMcpWizardStateFromRegistryEntry,
  isMcpWizardBasicsValid,
  isOAuthCompletedMessage,
  keyValueRowsToRecord,
} from '../mcp-wizard-form-state'
import type { McpRegistryEntry } from '@/lib/types/mcp'

describe('mcp wizard form state', () => {
  it('builds a network payload without local process settings', () => {
    const state = createInitialMcpWizardState()
    const payload = buildMcpServerPayload({
      ...state,
      name: 'Docs',
      transport: 'streamable_http',
      url: 'https://example.com/mcp',
      headers: [{ key: 'X-Test', value: 'ok' }],
    })

    expect(payload).toMatchObject({
      name: 'Docs',
      transport: 'streamable_http',
      url: 'https://example.com/mcp',
      headers: { 'X-Test': 'ok' },
    })
    expect(payload).not.toHaveProperty('command')
    expect(payload).not.toHaveProperty('env_vars')
    expect(payload).not.toHaveProperty('args')
  })

  it('maps registry entries into a complete form state and registry payload', () => {
    const entry: McpRegistryEntry = {
      key: 'atlassian-rovo',
      display_name: 'Atlassian Rovo',
      description: 'Rovo tools',
      icon_id: 'server',
      transport: 'streamable_http',
      url: 'https://example.com/mcp',
      command: null,
      args: null,
      env_vars: { ROVO_TOKEN: 'secret' },
      credential_definition_key: 'mcp_oauth2',
      documentation_url: null,
    }

    const state = createMcpWizardStateFromRegistryEntry(entry)

    expect(state).toMatchObject({
      registryKey: 'atlassian-rovo',
      name: 'Atlassian Rovo',
      credentialDefinitionFilter: 'mcp_oauth2',
    })
    expect(state).not.toHaveProperty('envVars')
    expect(
      isMcpWizardBasicsValid(
        createMcpWizardStateFromRegistryEntry({
          ...entry,
          transport: 'stdio',
          command: 'unused',
        }),
      ),
    ).toBe(false)
    expect(buildMcpProbePayload({ ...state, credentialId: 'cred-1' })).toEqual({
      registry_key: 'atlassian-rovo',
      credential_id: 'cred-1',
    })
    expect(buildMcpRegistryPayload({ ...state, credentialId: 'cred-1' })).toEqual({
      registry_key: 'atlassian-rovo',
      name: 'Atlassian Rovo',
      credential_id: 'cred-1',
    })
  })

  it('validates basics by transport-specific required fields', () => {
    const state = createInitialMcpWizardState()

    expect(isMcpWizardBasicsValid(state)).toBe(false)
    expect(isMcpWizardBasicsValid({ ...state, name: 'HTTP', url: 'https://example.com' })).toBe(
      true,
    )
    expect(isMcpWizardBasicsValid({ ...state, name: 'stdio', transport: 'stdio' })).toBe(false)
    expect(
      isMcpWizardBasicsValid({
        ...state,
        name: 'stdio',
        transport: 'stdio',
        url: 'https://example.com',
      }),
    ).toBe(false)
    expect(isMcpWizardBasicsValid({ ...state, name: 'Preset', registryKey: 'rovo' })).toBe(true)
  })

  it('keeps only named key value rows', () => {
    expect(
      keyValueRowsToRecord([
        { key: ' Authorization ', value: 'Bearer token' },
        { key: '', value: 'ignored' },
      ]),
    ).toEqual({ Authorization: 'Bearer token' })
  })

  it('narrows oauth completion messages without accepting malformed payloads', () => {
    expect(isOAuthCompletedMessage({ type: 'moldy.oauth.completed', credentialId: 'cred-1' })).toBe(
      true,
    )
    expect(isOAuthCompletedMessage({ type: 'moldy.oauth.completed', credentialId: 1 })).toBe(false)
    expect(isOAuthCompletedMessage({ type: 'other' })).toBe(false)
  })
})
