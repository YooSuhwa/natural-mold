import { expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { moldyCommandInput } from '../moldy-agent-input'

const fixtures = JSON.parse(readFileSync('../docs/contracts/moldy-eg-v1/cases.json', 'utf8'))
const example = (id: string) => fixtures.find((row: { id: string }) => row.id === id).request

it('preserves main generation and checkpoint on a send and stored retry', () => {
  for (const id of ['main', 'retry']) {
    const request = example(id)
    const { main, ...options } = request.forwardedProps.moldy
    if (id === 'main') delete options.operation
    const wire = moldyCommandInput(
      { ...request, forwardedProps: { moldy: options } },
      request.threadId,
      undefined,
      undefined,
      main,
    )
    expect(wire.forwardedProps).toEqual({ moldy: { ...options, main } })
    expect(wire.messages).toEqual(request.messages)
    expect(wire.threadId).not.toEqual(main.main_conversation_id)
  }
})

it('never drops an invalid main context to send as an ordinary conversation', () => {
  const request = example('main')
  expect(() =>
    moldyCommandInput({ ...request, forwardedProps: {} }, request.threadId, undefined, undefined, {
      ...request.forwardedProps.moldy.main,
      context_revision: 0,
    }),
  ).toThrow()
})

it('keeps inline order in a live turn and queue and refuses an unbound retry or ninth resource', () => {
  const request = example('main')
  const main = request.forwardedProps.moldy.main
  const choices = {
    version: 1,
    bindings: [{ key: 'r0', kind: 'agent', id: crypto.randomUUID(), revision: '7' }],
    segments: [
      { ref: 'r0', display: '@리서처' },
      { text: ' 보고서' },
      { ref: 'r0', display: '@리서처' },
    ],
  }
  const messages = [{ role: 'user', id: 'message', content: '@리서처 보고서@리서처' }]
  const send = (props: object) =>
    moldyCommandInput(
      { ...request, messages, forwardedProps: props },
      request.threadId,
      undefined,
      undefined,
      main,
    )
  for (const props of [
    { runConfig: { moldy_refs: choices } },
    { moldy: { composerRefs: choices } },
  ]) {
    expect(send(props).forwardedProps).toEqual({ moldy: { composerRefs: choices, main } })
  }
  const resources = Array.from({ length: 8 }, () => ({ kind: 'file', id: crypto.randomUUID() }))
  expect(() => send({ moldy: { composerRefs: choices, resourceContext: { resources } } })).toThrow()
  expect(
    send({
      moldy: { composerRefs: choices, resourceContext: { resources: resources.slice(0, 7) } },
    }).messages,
  ).toEqual(messages)
  expect(() =>
    send({
      moldy: { composerRefs: choices, operation: 'retry', retryInputId: crypto.randomUUID() },
    }),
  ).toThrow()
  expect(() =>
    send({
      moldy: { composerRefs: { ...choices, segments: [{ text: '@리서처 보고서@리서처' }] } },
    }),
  ).toThrow()
})

it('binds the displayed access revision only to validated main commands, never to a resume or untrusted config', () => {
  const revision = 'af'.repeat(32)
  for (const id of ['main', 'retry']) {
    const request = example(id)
    const { main, ...options } = request.forwardedProps.moldy
    if (id === 'main') delete options.operation
    const input = { ...request, forwardedProps: { moldy: options } }
    const send = (props: object, address = main, version = revision) =>
      moldyCommandInput(
        { ...input, ...props },
        request.threadId,
        undefined,
        undefined,
        address,
        version,
      )
    expect(send({}).forwardedProps).toEqual({
      moldy: { ...options, main, accessRevision: revision },
    })
    expect(send({ resume: [{ status: 'resolved' }] }).forwardedProps).toEqual({})
    expect(() => send({}, main, 'full')).toThrow()
    expect(() =>
      moldyCommandInput(input, request.threadId, undefined, undefined, undefined, revision),
    ).toThrow()
    for (const unsafe of [
      { accessRevision: revision },
      { access: 'full' },
      { action_ids: ['moldy_save_private_draft'] },
    ]) {
      expect(() =>
        send({ forwardedProps: { runConfig: { moldy: { ...options, ...unsafe } } } }),
      ).toThrow()
    }
  }
})
