import { createStore, Provider } from 'jotai'
import { beforeEach, expect, it, vi } from 'vitest'
import { render, screen, userEvent } from '../../../../tests/test-utils'
import { ChatConversationContext } from '@/components/chat/conversation-context'
import { chatRightRailAtom } from '@/lib/stores/chat-right-rail'
import { OpenConversion } from '../open-conversion'

const action = vi.hoisted(() => ({ mutate: vi.fn(), isPending: false, isError: false }))
vi.mock('@/lib/hooks/use-working-document', () => ({
  useWorkingDocument: () => ({ loaded: true, action }),
}))
vi.mock('@/lib/chat/use-document-uploads', () => ({
  useDocumentCapabilities: () => ({ data: { formats: {} } }),
}))
vi.mock('@/lib/hooks/use-artifact-library', () => ({
  useRecordArtifactOpened: () => ({ mutate: vi.fn() }),
}))
vi.mock('@/lib/hooks/use-conversation-artifacts', () => ({
  useConversationArtifacts: () => ({
    data: ['other', 'result'].map((id) => ({
      id,
      version_id: 'created',
      extension: 'md',
      display_name: '같은 이름.md',
      size_bytes: 120,
      download_url: '/api/artifacts/' + id + '/download?version_id=created',
    })),
  }),
}))

beforeEach(() => {
  action.mutate.mockReset()
})

function mount({ active = 'chat', version = 'created', original = false } = {}) {
  const store = createStore()
  render(
    <Provider store={store}>
      <ChatConversationContext.Provider value={active}>
        <OpenConversion cid="chat" id="result" version={version} original={original} />
      </ChatConversationContext.Provider>
    </Provider>,
  )
  return () => store.get(chatRightRailAtom)
}

it('changes the panel only when the exact conversion has been bound', async () => {
  const rail = mount()
  expect(screen.getByRole('link', { name: '변환본 다운로드' })).toHaveAttribute(
    'href',
    expect.stringContaining('/result/download?version_id=created'),
  )
  await userEvent.click(screen.getByRole('button', { name: '변환본 열기' }))
  expect(rail().mode).toBe('none')
  expect(action.mutate).toHaveBeenCalledWith(
    { id: 'result', version_id: 'created' },
    expect.objectContaining({ onSuccess: expect.any(Function) }),
  )
  action.mutate.mock.calls[0][1].onSuccess()
  expect(rail()).toMatchObject({
    mode: 'artifacts',
    artifacts: { selectedArtifactId: 'result', conversationId: 'chat' },
  })
})

it('opens the source without changing the working document', async () => {
  const rail = mount({ original: true })
  await userEvent.click(screen.getByRole('button', { name: '변환 전 문서 열기' }))
  expect(action.mutate).not.toHaveBeenCalled()
  expect(rail().mode).toBe('artifacts')
  expect(screen.queryByRole('link')).toBeNull()
})

it.each([{ active: 'another' }, { version: 'old' }])(
  'hides the receipt after a change to %o',
  (props) => {
    mount(props)
    expect(screen.queryByRole('button')).toBeNull()
    expect(screen.queryByRole('link')).toBeNull()
  },
)
