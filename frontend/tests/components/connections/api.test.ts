import * as client from '@/lib/api/client'
import { connectionsApi, connectionProvidersApi } from '@/lib/api/connections'
import { credentialBindingsApi } from '@/lib/api/credential-bindings'

const resource = { type: 'tool' as const, id: 'first' }
const root = '/api/connections'
const account = {
  definition_key: 'notes',
  provider_key: 'demo',
  label: '업무용',
  resource,
}

afterEach(() => {
  vi.restoreAllMocks()
})

const version = '"private"'
const headers = { 'If-Match': version }

it('현재 사용자에게 발급된 버전으로 시작하고 새 단계마다 직전 응답 버전을 돌려준다', async () => {
  const send = vi.spyOn(client, 'apiFetch').mockResolvedValue({})
  const raw = vi
    .spyOn(client, 'apiFetchResponse')
    .mockResolvedValueOnce(Response.json([{ id: 'item' }], { headers: { etag: version } }))
    .mockResolvedValueOnce(
      Response.json(
        { kind: 'form', connection_id: 'a/b', fields: [] },
        { headers: { etag: '"form"' } },
      ),
    )
    .mockResolvedValueOnce(
      Response.json({ kind: 'active', connection_id: 'a/b' }, { headers: { etag: '"saved"' } }),
    )
    .mockResolvedValueOnce(Response.json({ id: 'a/b' }, { headers: { etag: '"saved"' } }))
    .mockResolvedValueOnce(
      Response.json({ kind: 'redirect', connection_id: 'a/b' }, { headers: { etag: '"renew"' } }),
    )
  await connectionsApi.catalog()
  expect(send).toHaveBeenCalledWith(root + '/catalog')
  const snapshot = await connectionsApi.list('notes')
  expect(snapshot).toEqual({ items: [{ id: 'item', version }], version })
  expect(raw).toHaveBeenCalledWith(root + '?definition_key=notes')
  const start = await connectionsApi.start(account, snapshot.version)
  expect(raw).toHaveBeenCalledWith(root + '/start', {
    method: 'POST',
    body: JSON.stringify(account),
    headers,
  })
  expect(start.version).toEqual('"form"')
  const complete = await connectionsApi.complete('a/b', { workspace: 'example' }, start.version)
  expect(raw).toHaveBeenCalledWith(root + '/a%2Fb/complete', {
    method: 'POST',
    body: JSON.stringify({ data: { workspace: 'example' } }),
    headers: { 'If-Match': '"form"' },
  })
  expect(complete.version).toBe('"saved"')
  const saved = await connectionsApi.get('a/b')
  expect(saved.version).toBe(complete.version)
  const renewal = await connectionsApi.reconnect('a/b', ['calendar'], saved.version)
  expect(raw).toHaveBeenCalledWith(root + '/a%2Fb/reconnect', {
    method: 'POST',
    body: JSON.stringify({ scopes: ['calendar'] }),
    headers: { 'If-Match': '"saved"' },
  })
  expect(renewal.version).toBe('"renew"')
  await connectionsApi.update('item', { label: '개인용' }, version)
  expect(send).toHaveBeenCalledWith(root + '/item', {
    method: 'PATCH',
    body: JSON.stringify({ label: '개인용' }),
    headers,
  })
  await connectionsApi.remove('item', version)
  expect(send).toHaveBeenCalledWith(root + '/item', { method: 'DELETE', headers })
})

it('목록 응답에 개인 버전이 빠지면 연결을 시작할 수 없다', async () => {
  vi.spyOn(client, 'apiFetchResponse').mockResolvedValue(Response.json([]))
  await expect(connectionsApi.list()).rejects.toThrow()
})

it('도구에 연결할 때 선택한 프로필과 기본 여부를, 해제할 때는 해당 프로필만 전달한다', async () => {
  const send = vi.spyOn(client, 'apiFetch').mockResolvedValue({})
  const path = '/api/credential-bindings/tool/first'
  await credentialBindingsApi.bindProfile('tool', 'first', 'other', false, version)
  expect(send).toHaveBeenCalledWith(path, {
    headers,
    method: 'PUT',
    body: JSON.stringify({ profile_id: 'other', is_default: false }),
  })
  await credentialBindingsApi.unbind('tool', 'first', 'other', version)
  expect(send).toHaveBeenCalledWith(path + '?profile_id=other', { method: 'DELETE', headers })
  await credentialBindingsApi.bind('tool', 'first', 'existing')
  expect(send).toHaveBeenCalledWith(path, {
    method: 'PUT',
    body: JSON.stringify({ credential_id: 'existing' }),
  })
  await credentialBindingsApi.unbind('tool', 'first')
  expect(send).toHaveBeenCalledWith(path, { method: 'DELETE' })
})

it('회사 공급자 설정의 ETag를 그대로 If-Match로 되돌려 보낸다', async () => {
  const path = '/api/tenants/company/connection-providers'
  const item = { provider_key: 'hub', enabled: true }
  const raw = vi
    .spyOn(client, 'apiFetchResponse')
    .mockResolvedValueOnce(Response.json({ items: [] }, { headers: { etag: '"v1"' } }))
    .mockResolvedValueOnce(Response.json(item, { headers: { etag: '"v2"' } }))
  expect(await connectionProvidersApi.list('company')).toEqual({ items: [], version: '"v1"' })
  expect(await connectionProvidersApi.update('company', 'hub', true, '"v1"')).toEqual({
    item,
    version: '"v2"',
  })
  expect(raw).toHaveBeenCalledWith(path + '/hub', {
    method: 'PUT',
    body: '{"enabled":true}',
    headers: { 'If-Match': '"v1"' },
  })
})
