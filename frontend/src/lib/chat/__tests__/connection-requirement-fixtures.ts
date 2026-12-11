import { parseConnectionRequirement, type ConnectionRequirement } from '../connection-requirement'

type Raw = Record<string, unknown>

/** A wire ConnectionRequirement v1 (snake_case), as the server sends it. */
export function wireRequirement(overrides: Raw = {}, connect: Raw = {}, resource: Raw = {}): Raw {
  return {
    version: 1,
    reason: 'missing',
    phase: 'admission',
    required: true,
    resource: { type: 'mcp_server', id: 'srv-1', name: 'Confluence', ...resource },
    tool_names: ['confluence_search'],
    fixable_by: 'me',
    ...overrides,
    connect: {
      kind: 'binding',
      credential_id: null,
      definition_key: 'mcp_oauth2',
      scope: null,
      owner_notified: false,
      owner_has_credential: false,
      ...connect,
    },
  }
}

/** The same requirement, parsed. */
export function connectionRequirement(
  overrides: Raw = {},
  connect: Raw = {},
  resource: Raw = {},
): ConnectionRequirement {
  const parsed = parseConnectionRequirement(wireRequirement(overrides, connect, resource))
  if (!parsed) throw new Error('connection requirement fixture did not parse')
  return parsed
}
