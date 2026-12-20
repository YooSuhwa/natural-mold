export default async function ({page, api, expect, step, messages, example, scriptedModelId}) {
  const t = messages.moldyHome
  const modelId = await scriptedModelId()
  const home = await api.get('/api/moldy/home')
  expect(home.main_conversation_id).toBeNull()
  const model = home.models.find(item => item.id === modelId)
  if (!model) throw Error('scripted model unavailable')
  const commands = []
  page.on('request',request=>{
    if(request.method()==='POST' && request.url().includes('/ag-ui/runs')) commands.push(request.postDataJSON().runId)
  })
  await page.goto('/')
  const input = page.getByPlaceholder(t.hint)
  await expect(input).toBeVisible({timeout:90000})
  await page.getByRole('combobox',{name:t.model}).click()
  await page.getByRole('option',{name:model.display_name,exact:true}).click()
  const sample = 'bridge-block@example.invalid'
  const blocked = page.waitForResponse(response=>response.request().method()==='POST' && response.url().includes('/ag-ui/runs'))
  await input.fill(sample)
  await input.press('Enter')
  const result = await blocked
  expect(result.status()).toBe(422)
  expect(await result.text()).toContain('CONVERSATION_GATE_POLICY_BLOCKED')
  await expect(page.getByText(t.notSent,{exact:true})).toBeVisible()
  await expect(page.getByText(messages.chat.page.recovery.gate_blocked,{exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:t.retry,exact:true})).toHaveCount(0)
  await expect(page.getByRole('button',{name:t.send,exact:true})).toBeDisabled()
  await expect(input).toHaveValue(sample)
  await input.press('Enter')
  await page.getByRole('button',{name:t.edit,exact:true}).click()
  await expect(input).toBeFocused()
  await input.fill(example.meetingPrompt)
  expect(commands).toHaveLength(1)
  await step('edited-after-block')
  await input.press('Enter')
  const answer=page.locator('[data-moldy-message-role="assistant"]').filter({hasText:example.agenda})
  await expect(answer).toHaveCount(1,{timeout:60000})
  expect(commands).toHaveLength(2)
  expect(new Set(commands).size).toBe(2)
  const id = (await api.get('/api/moldy/home')).main_conversation_id
  const history = JSON.stringify(await api.get('/api/conversations/'+id+'/messages'))
  expect(history).toContain(example.meetingPrompt)
  expect(history).not.toContain(sample)
  await step('accepted-revision')
  return { attempts:commands.length,accepted:1 }
}
