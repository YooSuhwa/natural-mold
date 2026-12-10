import { http, HttpResponse } from 'msw'

import { approvalsApi } from '@/lib/api/approvals'
import { server } from '../../setup'

const API_BASE = 'http://localhost:8001'

describe('approvalsApi.list', () => {
  function capture() {
    const seen: URL[] = []
    server.use(
      http.get(`${API_BASE}/api/approvals`, ({ request }) => {
        seen.push(new URL(request.url))
        return HttpResponse.json({ items: [] })
      }),
    )
    return seen
  }

  it('asks for every request of the caller by default', async () => {
    const seen = capture()
    await expect(approvalsApi.list('pending')).resolves.toEqual({ items: [] })

    expect(seen).toHaveLength(1)
    expect(seen[0].search).toBe('?status=pending')
  })

  it('narrows the list to the tasks of one conversation, with the id encoded', async () => {
    const seen = capture()
    await approvalsApi.list('pending', 'conv 1&status=done')

    expect(seen).toHaveLength(1)
    expect(seen[0].search).toBe('?status=pending&parent_conversation_id=conv%201%26status%3Ddone')
    expect(seen[0].searchParams.get('status')).toBe('pending')
    expect(seen[0].searchParams.get('parent_conversation_id')).toBe('conv 1&status=done')
  })
})
