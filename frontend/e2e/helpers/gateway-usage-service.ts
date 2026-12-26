import { z } from 'zod'
import { API_BASE, apiDeleteOk, apiGetJson, apiJson, apiPostJson, expect } from '../fixtures'
import { test as base } from './gateway-usage'

const slot = z.object({
  role: z.string(),
  inherits: z.boolean(),
  credential_id: z.uuid().nullable(),
  model_name: z.string().nullable(),
})
const settings = z.object({ items: z.array(slot) })

export const test = base.extend<{ serviceModel: void }>({
  serviceModel: [
    async ({ member, request }, provide) => {
      const url = API_BASE + '/api/tenants/' + member.org.tenant_id + '/llm-settings'
      const role = 'text_primary'
      const saved = settings
        .parse(await apiGetJson(request, url))
        .items.find((item) => item.role === role)
      if (!saved) throw new Error('회사의 텍스트 기본 모델 설정을 찾을 수 없습니다.')
      const credentials = API_BASE + '/api/system-credentials'
      const key = z.object({ id: z.uuid() }).parse(
        await apiPostJson(request, credentials, member.admin, {
          name: member.displayName + ' 시스템 모델',
          definition_key: 'openai_compatible',
          data: { api_key: member.model.apiKey, base_url: member.model.baseURL },
        }),
      )
      async function select(credential_id: string | null, model_name: string | null) {
        const response = await request.put(url, {
          headers: member.admin,
          data: { role, credential_id, model_name },
        })
        return settings
          .parse(await apiJson(response, '회사 텍스트 기본 모델 선택'))
          .items.find((item) => item.role === role)
      }
      try {
        expect(await select(key.id, member.model.name)).toMatchObject({
          inherits: false,
          credential_id: key.id,
          model_name: member.model.name,
        })
        await provide()
      } finally {
        const restored = await select(
          saved.inherits ? null : saved.credential_id,
          saved.inherits ? null : saved.model_name,
        )
        expect(restored).toEqual(saved)
        await apiDeleteOk(request, credentials + '/' + key.id, member.admin)
      }
    },
    { auto: true },
  ],
})
