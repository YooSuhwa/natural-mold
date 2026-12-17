import { Provider, createStore } from 'jotai'
import { act, fireEvent, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '../../../../../tests/test-utils'
import { chatArtifactsAtom } from '@/lib/stores/chat-artifacts'
import { chatRightRailAtom, chatRightRailWidthAtom } from '@/lib/stores/chat-right-rail'
import type { ArtifactSummary } from '@/lib/types'
import { ThreadScope, useApprovalNavigation } from '../../approval-navigation'
import { ChatRightRail } from '../chat-right-rail'
import * as childTasksApi from '@/lib/api/child-tasks'

vi.mock('../artifact-panel-content', () => ({
  ArtifactPanelContent: () => <div data-testid="artifact-panel-content" />,
}))

let splitParentWidth = 1366
let resizeObservers: ControlledResizeObserver[] = []
let resizeObserverDisconnects: ReturnType<typeof vi.fn>[] = []

class ControlledResizeObserver implements ResizeObserver {
  readonly observedTargets = new Set<Element>()
  readonly disconnect = vi.fn(() => {
    this.observedTargets.clear()
  })
  readonly observe = vi.fn((target: Element) => {
    this.observedTargets.add(target)
  })
  readonly unobserve = vi.fn((target: Element) => {
    this.observedTargets.delete(target)
  })

  constructor(readonly callback: ResizeObserverCallback) {
    resizeObservers.push(this)
    resizeObserverDisconnects.push(this.disconnect)
  }

  deliver(target: Element): boolean {
    if (!this.observedTargets.has(target)) return false
    this.callback([], this)
    return true
  }
}

function splitParentRect(width: number): DOMRect {
  return {
    bottom: 0,
    height: 0,
    left: 0,
    right: width,
    toJSON: () => ({}),
    top: 0,
    width,
    x: 0,
    y: 0,
  }
}

function renderInSplitParent(store: ReturnType<typeof createStore>) {
  return render(
    <div data-testid="rail-split-parent">
      <Provider store={store}>
        <ChatRightRail conversationId="conversation-1" />
      </Provider>
    </div>,
  )
}

function notifySplitParentResize(target: Element): number {
  return resizeObservers.filter((observer) => observer.deliver(target)).length
}

function installAnimationFrameStub(): void {
  Object.defineProperty(window, 'requestAnimationFrame', {
    configurable: true,
    value: (callback: FrameRequestCallback) => {
      callback(0)
      return 1
    },
  })
  Object.defineProperty(window, 'cancelAnimationFrame', {
    configurable: true,
    value: () => {},
  })
  Object.defineProperty(window, 'innerWidth', {
    configurable: true,
    value: 1366,
  })
}

function artifact(overrides: Partial<ArtifactSummary>): ArtifactSummary {
  return {
    id: 'artifact-1',
    agent_id: 'agent-1',
    conversation_id: 'conversation-1',
    assistant_msg_id: 'run-1',
    run_id: 'run-1',
    tool_call_id: null,
    source_tool_name: 'execute_in_skill',
    path: 'report.md',
    display_name: 'report.md',
    mime_type: 'text/markdown',
    extension: 'md',
    artifact_kind: 'markdown',
    size_bytes: 10,
    sha256: 'a'.repeat(64),
    status: 'ready',
    is_favorite: false,
    last_opened_at: null,
    preview_count: 0,
    download_count: 0,
    version_id: 'version-1',
    version_number: 1,
    created_at: '2026-06-05T00:00:00',
    updated_at: '2026-06-05T00:00:00',
    agent_name: null,
    conversation_title: null,
    url: '/api/conversations/conversation-1/artifacts/artifact-1',
    preview_url: '/api/conversations/conversation-1/artifacts/artifact-1/content',
    download_url: '/api/conversations/conversation-1/artifacts/artifact-1/download',
    ...overrides,
  }
}

describe('ChatRightRail', () => {
  beforeEach(() => {
    installAnimationFrameStub()
    window.localStorage.clear()
    splitParentWidth = 1366
    resizeObservers = []
    resizeObserverDisconnects = []
    vi.stubGlobal('ResizeObserver', ControlledResizeObserver)
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement,
    ) {
      return this.dataset.testid === 'rail-split-parent'
        ? splitParentRect(splitParentWidth)
        : splitParentRect(0)
    })
  })

  it('drops scoped child details when the active conversation changes to a new draft', async () => {
    const store = createStore()
    const resultText = 'original conversation result'
    const child: childTasksApi.ChildTask = {
      id: 'child-id',
      run_id: 'run-id',
      tool_call_id: 'call-id',
      role: 'researcher',
      status: 'completed',
      checkpointed: true,
      created_at: '2026-11-27T01:00:00Z',
      updated_at: '2026-11-27T01:01:00Z',
      result: resultText,
      instructions: [],
    }
    const list = vi.spyOn(childTasksApi, 'listChildTasks').mockResolvedValue({
      items: [child],
      next_offset: null,
      enabled: true,
      allow_legacy_details: false,
    })
    const detail = vi.spyOn(childTasksApi, 'getChildTask').mockResolvedValue(child)
    const selection = {
      mode: 'subagent' as const,
      subagent: {
        conversationId: 'conversation-1',
        childTaskId: child.id,
        toolCallId: child.tool_call_id,
        agentName: child.role,
      },
    }
    const rail = (id?: string | null) => (
      <Provider store={store}>
        <ChatRightRail conversationId={id} />
      </Provider>
    )

    store.set(chatRightRailAtom, selection)
    const original = render(rail('conversation-1'))
    expect((await screen.findAllByText(resultText)).length).toBeGreaterThan(0)
    original.unmount()
    list.mockClear()
    detail.mockClear()

    const draft = render(rail(null))
    expect(screen.queryByText(resultText)).not.toBeInTheDocument()
    expect(store.get(chatRightRailAtom)).toEqual({ mode: 'none' })
    expect(list).not.toHaveBeenCalled()
    expect(detail).not.toHaveBeenCalled()
    draft.unmount()

    store.set(chatRightRailAtom, selection)
    const other = render(rail('conversation-2'))
    expect(store.get(chatRightRailAtom)).toEqual({ mode: 'none' })
    expect(list).not.toHaveBeenCalled()
    other.unmount()

    store.set(chatRightRailAtom, selection)
    render(rail())
    expect((await screen.findAllByText(resultText)).length).toBeGreaterThan(0)
    expect(list.mock.calls.every(([id]) => id === 'conversation-1')).toBe(true)
    expect(detail.mock.calls.every(([id]) => id === 'conversation-1')).toBe(true)
  })

  it('widens a preview without covering the chat or changing its saved panel width', () => {
    const store = createStore()
    store.set(chatRightRailWidthAtom, 450)
    store.set(chatArtifactsAtom, {
      'conversation-1': {
        items: [artifact({ id: 'report', display_name: 'report.xlsx', extension: 'xlsx' })],
        selectedArtifactId: 'report',
      },
    })
    store.set(chatRightRailAtom, {
      mode: 'artifacts',
      artifacts: {
        conversationId: 'conversation-1',
        selectedArtifactId: 'report',
        view: 'preview',
      },
    })
    const { container } = render(
      <Provider store={store}>
        <div data-testid="rail-split-parent">
          <ChatRightRail conversationId="conversation-1" />
        </div>
      </Provider>,
    )
    const aside = container.querySelector('aside')
    fireEvent.click(screen.getByRole('button', { name: '문서 넓게 보기' }))
    expect(aside).toHaveStyle({ '--chat-right-rail-width': '846px' })
    expect(store.get(chatRightRailWidthAtom)).toBe(450)
    expect(screen.queryByRole('separator')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '이전 너비로 돌아가기' }))
    expect(aside).toHaveStyle({ '--chat-right-rail-width': '450px' })
  })

  it.each([390, 1366])('returns from preview to the same file list at %ipx', (width) => {
    splitParentWidth = width
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: width })
    const store = createStore()
    store.set(chatArtifactsAtom, {
      'conversation-1': {
        items: [artifact({ id: 'report' })],
        selectedArtifactId: 'report',
      },
    })
    store.set(chatRightRailAtom, {
      mode: 'artifacts',
      artifacts: {
        conversationId: 'conversation-1',
        selectedArtifactId: 'report',
        previewMode: 'code',
        wide: true,
      },
    })
    renderInSplitParent(store)
    fireEvent.click(screen.getByRole('button', { name: '파일 목록으로 돌아가기' }))
    expect(store.get(chatRightRailAtom)).toEqual({
      mode: 'artifacts',
      artifacts: { conversationId: 'conversation-1', selectedArtifactId: 'report', view: 'list' },
    })
    expect(screen.getByRole('heading', { name: '파일' })).toBeInTheDocument()
  })

  it('uses the selected file name as the artifact preview title', () => {
    const store = createStore()
    store.set(chatArtifactsAtom, {
      'conversation-1': {
        items: [
          artifact({ id: 'report', display_name: 'report.md', path: 'report.md' }),
          artifact({
            id: 'code',
            display_name: 'example.py',
            path: 'code/example.py',
            artifact_kind: 'code',
            extension: 'py',
            mime_type: 'text/x-python',
          }),
        ],
        selectedArtifactId: 'code',
      },
    })
    store.set(chatRightRailAtom, {
      mode: 'artifacts',
      artifacts: {
        conversationId: 'conversation-1',
        selectedArtifactId: 'code',
        view: 'preview',
      },
    })

    render(
      <Provider store={store}>
        <ChatRightRail conversationId="conversation-1" />
      </Provider>,
    )

    expect(screen.getAllByRole('heading', { name: 'example.py' }).length).toBeGreaterThan(0)
    expect(screen.queryByRole('heading', { name: '파일' })).not.toBeInTheDocument()
  })

  it('falls back to the current store selection when payload points to a deleted artifact', () => {
    const store = createStore()
    store.set(chatArtifactsAtom, {
      'conversation-1': {
        items: [
          artifact({ id: 'report', display_name: 'report.md', path: 'report.md' }),
          artifact({
            id: 'code',
            display_name: 'example.py',
            path: 'code/example.py',
            artifact_kind: 'code',
            extension: 'py',
            mime_type: 'text/x-python',
          }),
        ],
        selectedArtifactId: 'code',
      },
    })
    store.set(chatRightRailAtom, {
      mode: 'artifacts',
      artifacts: {
        conversationId: 'conversation-1',
        selectedArtifactId: 'deleted-artifact',
        view: 'preview',
      },
    })

    render(
      <Provider store={store}>
        <ChatRightRail conversationId="conversation-1" />
      </Provider>,
    )

    expect(screen.getAllByRole('heading', { name: 'example.py' }).length).toBeGreaterThan(0)
    expect(screen.queryByRole('heading', { name: '파일' })).not.toBeInTheDocument()
  })

  it('uses stable desktop rail and mobile full-screen classes for artifact shell', () => {
    const store = createStore()
    store.set(chatRightRailAtom, {
      mode: 'artifacts',
      artifacts: {
        conversationId: 'conversation-1',
        view: 'list',
      },
    })

    const { container } = render(
      <Provider store={store}>
        <ChatRightRail conversationId="conversation-1" />
      </Provider>,
    )

    const aside = container.querySelector('aside')
    expect(aside).toHaveClass('relative')
    expect(aside).toHaveStyle({
      '--chat-right-rail-width': '384px',
      width: 'var(--chat-right-rail-width)',
    })
    expect(container.querySelector('[data-slot="chat-right-rail-frame"]')).toHaveClass('w-full')
    expect(container.querySelector('[role="dialog"]')).toBeNull()
    expect(screen.getAllByTestId('artifact-panel-content')).toHaveLength(1)
  })

  it('keeps the artifact rail in the overlay through tablet widths before using the inline desktop split', () => {
    const store = createStore()
    store.set(chatRightRailAtom, {
      mode: 'artifacts',
      artifacts: {
        conversationId: 'conversation-1',
        view: 'list',
      },
    })

    const { container } = render(
      <Provider store={store}>
        <ChatRightRail conversationId="conversation-1" />
      </Provider>,
    )

    expect(container.querySelector('aside')).toHaveClass('hidden', 'xl:block')
    expect(container.querySelector('[role="dialog"]')).toBeNull()
    expect(screen.getAllByTestId('artifact-panel-content')).toHaveLength(1)
    expect(screen.getByRole('separator', { name: '파일 패널 크기 조절' })).toHaveClass('xl:flex')
  })

  it('resizes the desktop rail and persists the last stable width', () => {
    const store = createStore()
    store.set(chatRightRailAtom, {
      mode: 'artifacts',
      artifacts: {
        conversationId: 'conversation-1',
        view: 'list',
      },
    })

    const { container } = render(
      <Provider store={store}>
        <ChatRightRail conversationId="conversation-1" />
      </Provider>,
    )

    const aside = container.querySelector('aside')
    const handle = screen.getByRole('separator', { name: '파일 패널 크기 조절' })

    fireEvent.pointerDown(handle, { clientX: 400, pointerId: 1 })
    fireEvent.pointerMove(handle, { clientX: 240, pointerId: 1 })
    expect(aside).toHaveStyle({ '--chat-right-rail-width': '544px' })

    fireEvent.pointerUp(handle, { clientX: 240, pointerId: 1 })

    expect(store.get(chatRightRailWidthAtom)).toBe(544)
    expect(window.localStorage.getItem('moldy.chatRightRail.widthPx')).toBe('544')
  })

  it('clamps the desktop rail by its split parent instead of a wider browser viewport', async () => {
    const store = createStore()
    store.set(chatRightRailWidthAtom, 720)
    store.set(chatRightRailAtom, {
      mode: 'artifacts',
      artifacts: {
        conversationId: 'conversation-1',
        view: 'list',
      },
    })

    splitParentWidth = 1000
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1440 })
    const { container } = renderInSplitParent(store)

    const aside = container.querySelector('aside')
    await waitFor(() => {
      expect(aside).toHaveStyle({ '--chat-right-rail-width': '480px' })
    })
    expect(screen.getByRole('separator', { name: '파일 패널 크기 조절' })).toHaveAttribute(
      'aria-valuemax',
      '480',
    )
  })

  it('reclamps on split parent shrink and grow without a window resize', async () => {
    const store = createStore()
    store.set(chatRightRailWidthAtom, 720)
    store.set(chatRightRailAtom, {
      mode: 'artifacts',
      artifacts: { conversationId: 'conversation-1', view: 'list' },
    })
    splitParentWidth = 1100
    const { container } = renderInSplitParent(store)
    const aside = container.querySelector('aside')
    const splitParent = screen.getByTestId('rail-split-parent')

    await waitFor(() => {
      expect(aside).toHaveStyle({ '--chat-right-rail-width': '580px' })
    })
    const viewer = screen.getByTestId('artifact-panel-content')
    splitParentWidth = 800
    act(() => {
      notifySplitParentResize(splitParent)
    })
    expect(container.querySelector('[role="dialog"]')).toContainElement(viewer)
    expect(screen.getByTestId('artifact-panel-content')).toBe(viewer)
    splitParentWidth = 1100
    act(() => {
      notifySplitParentResize(splitParent)
    })
    expect(container.querySelector('[role="dialog"]')).toBeNull()
    expect(screen.getByTestId('artifact-panel-content')).toBe(viewer)
    expect(resizeObservers).toHaveLength(1)
    expect(resizeObservers[0]?.observe).toHaveBeenCalledExactlyOnceWith(splitParent)

    splitParentWidth = 1000
    expect(notifySplitParentResize(document.body)).toBe(0)
    expect(aside).toHaveStyle({ '--chat-right-rail-width': '580px' })
    act(() => {
      expect(notifySplitParentResize(splitParent)).toBe(1)
    })
    await waitFor(() => {
      expect(aside).toHaveStyle({ '--chat-right-rail-width': '480px' })
    })

    splitParentWidth = 1300
    act(() => {
      expect(notifySplitParentResize(splitParent)).toBe(1)
    })
    await waitFor(() => {
      expect(aside).toHaveStyle({ '--chat-right-rail-width': '720px' })
    })
  })

  it('uses the existing overlay shell when the split parent cannot fit chat and rail minimums', async () => {
    const store = createStore()
    store.set(chatRightRailAtom, {
      mode: 'artifacts',
      artifacts: { conversationId: 'conversation-1', view: 'list' },
    })
    splitParentWidth = 800
    const { container } = renderInSplitParent(store)

    await waitFor(() => {
      expect(container.querySelector('aside')).toHaveClass('fixed', 'inset-0')
      expect(container.querySelector('aside')).not.toHaveClass('xl:block')
      expect(container.querySelector('[role="dialog"]')).not.toHaveClass('xl:hidden')
    })
  })

  it('disconnects its split parent observer when the rail unmounts', () => {
    const store = createStore()
    const { unmount } = renderInSplitParent(store)
    const splitParent = screen.getByTestId('rail-split-parent')

    unmount()

    expect(resizeObserverDisconnects).toHaveLength(1)
    expect(resizeObserverDisconnects[0]).toHaveBeenCalledOnce()
    expect(notifySplitParentResize(splitParent)).toBe(0)
  })

  it('closes below the collapse threshold without overwriting the last stable width', () => {
    const store = createStore()
    store.set(chatRightRailWidthAtom, 420)
    store.set(chatRightRailAtom, {
      mode: 'artifacts',
      artifacts: {
        conversationId: 'conversation-1',
        view: 'list',
      },
    })

    const { container } = render(
      <Provider store={store}>
        <ChatRightRail conversationId="conversation-1" />
      </Provider>,
    )

    const aside = container.querySelector('aside')
    const handle = screen.getByRole('separator', { name: '파일 패널 크기 조절' })

    fireEvent.pointerDown(handle, { clientX: 400, pointerId: 1 })
    fireEvent.pointerMove(handle, { clientX: 700, pointerId: 1 })

    expect(aside).toHaveStyle({ '--chat-right-rail-width': '120px' })
    expect(handle).toHaveAttribute('data-collapse-preview', 'true')

    fireEvent.pointerUp(handle, { clientX: 700, pointerId: 1 })

    expect(store.get(chatRightRailAtom)).toEqual({ mode: 'none' })
    expect(store.get(chatRightRailWidthAtom)).toBe(420)
  })

  it('returns from a file overlay only to an active request in this conversation', async () => {
    const media = window.matchMedia('(width < 80rem)')
    vi.spyOn(window, 'matchMedia').mockReturnValue({ ...media, matches: true })
    const store = createStore()
    store.set(chatRightRailAtom, {
      mode: 'artifacts',
      artifacts: { conversationId: 'conversation-1', view: 'list' },
    })
    function Request() {
      return <div data-testid="request" ref={useApprovalNavigation()?.register} tabIndex={-1} />
    }
    const view = (id: string, pending = true) => (
      <Provider store={store}>
        <ThreadScope conversationId={id}>{pending && <Request />}</ThreadScope>
        <ChatRightRail conversationId="conversation-1" />
      </Provider>
    )
    const { rerender } = render(view('other'))
    expect(screen.queryByText('승인 요청으로 이동')).toBeNull()
    rerender(view('conversation-1'))
    expect(screen.getByRole('button', { name: '승인 요청으로 이동' })).toBeVisible()
    rerender(view('conversation-1', false))
    expect(screen.queryByText('승인 요청으로 이동')).toBeNull()
    rerender(view('conversation-1'))
    const request = screen.getByTestId('request')
    request.scrollIntoView = vi.fn()
    expect(request).not.toHaveFocus()
    fireEvent.click(screen.getByRole('button', { name: '승인 요청으로 이동' }))
    expect(store.get(chatRightRailAtom)).toEqual({ mode: 'none' })
    await waitFor(() => expect(request).toHaveFocus())
    expect(request.scrollIntoView).toHaveBeenCalledWith({ block: 'start' })
  })

  it('keeps artifact close controls on the left for overlay list and preview headers', () => {
    const media = window.matchMedia('(width < 80rem)')
    vi.spyOn(window, 'matchMedia').mockReturnValue({ ...media, matches: true })
    const listStore = createStore()
    listStore.set(chatRightRailAtom, {
      mode: 'artifacts',
      artifacts: {
        conversationId: 'conversation-1',
        view: 'list',
      },
    })

    const { container: listContainer } = render(
      <Provider store={listStore}>
        <ChatRightRail conversationId="conversation-1" />
      </Provider>,
    )

    const layer = listContainer.querySelector('[role="dialog"] > div')
    expect(layer).toHaveClass('moldy-artifact-mobile-layer')
    expect(layer).not.toHaveClass('moldy-right-rail-mobile')
    expect(screen.getAllByTestId('artifact-panel-content')).toHaveLength(1)
    const listHeader = listContainer.querySelector('[role="dialog"] header')
    const listCloseButtons = Array.from(
      listHeader?.querySelectorAll('button[aria-label="패널 닫기"]') ?? [],
    )
    expect(listCloseButtons[0]).toHaveClass('xl:hidden')
    expect(listHeader?.firstElementChild).toBe(listCloseButtons[0])
    expect(listCloseButtons[1]).toHaveClass('hidden', 'xl:inline-flex')

    const previewStore = createStore()
    previewStore.set(chatArtifactsAtom, {
      'conversation-1': {
        items: [artifact({ id: 'report', display_name: 'report.md', path: 'report.md' })],
        selectedArtifactId: 'report',
      },
    })
    previewStore.set(chatRightRailAtom, {
      mode: 'artifacts',
      artifacts: {
        conversationId: 'conversation-1',
        selectedArtifactId: 'report',
        view: 'preview',
      },
    })

    const { container: previewContainer } = render(
      <Provider store={previewStore}>
        <ChatRightRail conversationId="conversation-1" />
      </Provider>,
    )

    const previewHeader = previewContainer.querySelector('[role="dialog"] header')
    const previewCloseButtons = Array.from(
      previewHeader?.querySelectorAll('button[aria-label="패널 닫기"]') ?? [],
    )
    expect(previewCloseButtons[0]).toHaveClass('xl:hidden')
    expect(previewHeader?.firstElementChild).toBe(previewCloseButtons[0])
    expect(previewCloseButtons.at(-1)).toHaveClass('hidden', 'xl:inline-flex')
  })
})
