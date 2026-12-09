import { z } from 'zod'
import { API_BASE, apiDeleteOk, apiGetJson, apiPostJson, expect, loginApi, test } from './fixtures'
import { scriptedModelId } from './helpers/scripted-model'

test('the seeded chat model remains selectable when a small-window fixture sorts first', async ({
  request,
}) => {
  const headers = await loginApi(request)
  const url = API_BASE + '/api/models'
  const fixture = z.object({ id: z.string() }).parse(
    await apiPostJson(request, url, headers, {
      provider: 'e2e_scripted',
      model_name: 'small-window-' + crypto.randomUUID(),
      display_name: '000 Small Window',
      context_window: 4096,
    }),
  )
  try {
    const catalog = z
      .array(
        z.object({
          id: z.string(),
          provider: z.string(),
          model_name: z.string(),
        }),
      )
      .parse(await apiGetJson(request, url))
    const selectedId = await scriptedModelId(request)
    const selected = catalog.find((model) => model.id === selectedId)
    expect(selected?.model_name).toBe('document-artifact-scripted')
    const fixtureIndex = catalog.findIndex((model) => model.id === fixture.id)
    expect(fixtureIndex).toBeGreaterThanOrEqual(0)
    expect(fixtureIndex).toBeLessThan(catalog.findIndex((model) => model.id === selected?.id))
  } finally {
    await apiDeleteOk(request, url + '/' + fixture.id, headers)
  }
})
