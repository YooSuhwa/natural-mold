import assert from 'node:assert/strict'
import { request } from './fault-support.mjs'

export const strictMarkers = [
  '홍길동', '010-0000-0000', 'strict.fixture@example.invalid', 'fixture.output@example.invalid',
]
export const strictMasks = ['[이름]', '[전화번호]', '[이메일]']
export const strictInput = strictMarkers.slice(0, 3).join(' ') + ' E2E_CONVERSATION_GATE'
export const strictPolicy = {
  web_mode: 'enforce', prohibit_original: true, on_detection: 'redact',
  required_detector: 'kr_model', output_hold: 'complete', entity_actions: {},
}

export function assertNoOriginal(value, surface) {
  const text = typeof value === 'string' ? value : JSON.stringify(value)
  assert.ok(!strictMarkers.some(marker => text.includes(marker)), 'original found at ' + surface)
}

// Install in Chromium with page.addInitScript() before visiting the member chat.
export function observeOriginalBubbles(markers) {
  window.strictOriginalVisible = false
  window.strictAssistantDisplay = {partial: false, complete: false}
  const measure = () => {
    const nodes = document.querySelectorAll('[data-moldy-message-role="user"] [data-chat-quote-text], [data-moldy-message-role="assistant"] .prose-chat')
    if ([...nodes].some(node => node.getClientRects().length && markers.some(value => node.innerText.includes(value)))) {
      window.strictOriginalVisible = true
    }
    for (const body of document.querySelectorAll('[data-moldy-message-role="assistant"] .prose-chat')) {
      if (!body.getClientRects().length || !body.innerText.trim()) continue
      if (body.innerText.includes('Gate stream complete.')) window.strictAssistantDisplay.complete = true
      else window.strictAssistantDisplay.partial = true
    }
  }
  new MutationObserver(measure).observe(document, {subtree: true, childList: true, characterData: true})
}

export function recordConversationErrors(page) {
  const failures = []
  const record = response => {
    const url = new URL(response.url())
    if (response.status() < 400 || !url.pathname.startsWith('/api/conversations/')) return
    const [, , , conversation, ...route] = url.pathname.split('/')
    const endpoint = conversation === 'page' ? 'conversation-list-page' : route.join('/') || 'conversation'
    failures.push(response.json().catch(() => ({})).then(data => ({
      method: response.request().method(), endpoint,
      status: response.status(), code: data.error?.code,
    })))
  }
  page.on('response', record)
  return {stop: async () => {
    page.off('response', record)
    return Promise.all(failures)
  }}
}

export async function withStrictDetector(admin, check, detectorUrl = process.env.GATE_VERIFY_DETECTOR_URL) {
  const url = new URL(detectorUrl)
  assert.ok(url.origin === 'http://127.0.0.1:' + url.port && url.href === url.origin + '/',
    'set GATE_VERIFY_DETECTOR_URL to the isolated Schift loopback origin')
  const path = '/api/guardrail-model-settings'
  const previous = await admin.api.get(path)
  const saved = await request(admin, 'PUT', path, {enabled: true, url: url.origin, credential_id: null})
  assert.equal(saved.status(), 200)
  try {
    return await check()
  } finally {
    const restored = previous.source === 'saved'
      ? await request(admin, 'PUT', path, {enabled: previous.enabled, url: previous.url, credential_id: previous.credential_id})
      : await request(admin, 'DELETE', path)
    assert.ok(restored.ok(), 'restore the private detector installation')
  }
}
