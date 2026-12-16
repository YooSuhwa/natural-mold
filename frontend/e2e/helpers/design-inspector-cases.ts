import { expect, type Page } from '@playwright/test'
import { regionViolations } from './design-baseline'
import { inspectDesign } from './inspect-design'

export async function checkInspector(page: Page, touch: boolean) {
  const size = touch ? 44 : 24
  const name = 'UnbrokenResource'.repeat(5)
  await page.setViewportSize({ width: 320, height: 450 })
  await page.setContent(`
    <main>
      <section style="overflow:hidden;width:120px"><h3>${name}</h3></section>
      <details><summary style="height:${size - 1}px">Read</summary></details>
      <div style="overflow:clip;height:20px">
        <button style="width:90px;height:44px">Next</button>
      </div>
    </main>`)
  const root = page.getByRole('main')
  const issues = await root.evaluate(inspectDesign, { checkText: true })
  expect(issues).toContain('clipped text H3 inside SECTION')
  expect(issues).toContain('vertically clipped target BUTTON')
  expect(issues).toContainEqual(
    expect.stringMatching(new RegExp('small target SUMMARY .* < ' + size)),
  )
  await page.setContent(`
    <main>
      <section style="overflow:hidden;width:120px">
        <h3 style="overflow-wrap:anywhere">${name}</h3>
        <div style="overflow:auto;height:70px">
          <p style="overflow-wrap:anywhere">${name}</p>
          <button style="width:90px;height:44px">Next</button>
        </div>
      </section>
      <details><summary style="height:${size}px">Read</summary></details>
    </main>`)
  expect(await root.evaluate(inspectDesign, { checkText: true })).toEqual([])
  const value =
    '<span class="truncate" style="display:block;overflow:hidden;white-space:nowrap;text-overflow:ellipsis">' +
    name +
    '</span>'
  const trigger = '<button role="combobox" aria-expanded="false" style="width:100px;height:44px">'
  await page.setContent('<main>' + trigger + value + '</button></main>')
  expect(await root.evaluate(inspectDesign, { checkText: true })).toEqual([])
  await page.setContent(
    '<main><button style="width:100px;height:44px">' + value + '</button></main>',
  )
  expect(await root.evaluate(inspectDesign, { checkText: true })).toContain(
    'clipped text SPAN inside SPAN',
  )
  await page.setContent('<main>' + trigger + value.replace('ellipsis', 'clip') + '</button></main>')
  expect(await root.evaluate(inspectDesign, { checkText: true })).toContain(
    'clipped text SPAN inside SPAN',
  )
  for (const edge of ['left', 'right']) {
    const shell = (gutter: number) =>
      '<div class="moldy-dialog-shell" style="position:fixed;width:200px;' +
      edge +
      ':' +
      gutter +
      'px"><main>Content</main></div>'
    await page.setContent(shell(8))
    expect(await root.evaluate(inspectDesign)).toContain('dialog outside 1rem gutters')
    await page.setContent(shell(16))
    expect(await root.evaluate(inspectDesign)).toEqual([])
  }
  const reviewed = { checkText: true, knownTitle: { selector: 'h2', text: name, width: 320 } }
  const heading = '<h2>' + name + '</h2>'
  await page.setContent(
    '<body style="overflow:hidden"><main style="width:90px;overflow:hidden">' +
      heading +
      '</main></body>',
  )
  expect(await root.evaluate(inspectDesign, reviewed)).toEqual([])
  expect(
    await root.evaluate(inspectDesign, {
      ...reviewed,
      knownTitle: { ...reviewed.knownTitle, text: 'Other' },
    }),
  ).toContain('clipped text H2 inside MAIN')
  await page.setContent(
    '<main style="width:90px;overflow:hidden">' + heading + '<p>' + name + '</p></main>',
  )
  expect(await root.evaluate(inspectDesign, reviewed)).toContain('clipped text P inside MAIN')
  await page.setContent(
    '<main style="width:90px;overflow:hidden">' +
      heading +
      '<div style="width:5000px"></div></main>',
  )
  expect(await root.evaluate(inspectDesign, reviewed)).toContain('horizontal overflow')
  await page.setContent(`
    <main>
      <button id="picker" role="combobox" data-slot="select-trigger" aria-expanded="false"></button>
      <button id="unnamed"></button>
    </main>`)
  const all = await regionViolations(page, root)
  expect(all).toContainEqual(['button-name', ['#picker']])
  const remaining = await regionViolations(page, root, 1)
  expect(remaining).toContainEqual(['button-name', ['#unnamed']])
  expect(remaining).not.toContainEqual(['button-name', ['#picker']])
  expect(await regionViolations(page, root, 2)).toEqual(all)

  if (touch) {
    const options = { knownTouchTargets: [{ selector: 'button', count: 1, width: 28, height: 28 }] }
    const button = '<button style="width:28px;height:28px;padding:0">X</button>'
    await page.setContent('<main>' + button + '</main>')
    expect(await root.evaluate(inspectDesign)).toContain('small target BUTTON 28.0×28.0 < 44')
    expect(await root.evaluate(inspectDesign, options)).toEqual([])
    await page.setContent('<main>' + button + button + '</main>')
    expect(await root.evaluate(inspectDesign, options)).toContain(
      'small target BUTTON 28.0×28.0 < 44',
    )
    await page.setContent('<main>' + button.replaceAll('28px', '27px') + '</main>')
    expect(await root.evaluate(inspectDesign, options)).toContain(
      'small target BUTTON 27.0×27.0 < 44',
    )
  }
}
