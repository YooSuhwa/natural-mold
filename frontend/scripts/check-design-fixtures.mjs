import assert from 'node:assert/strict'
import { inspectDesign } from '../e2e/helpers/inspect-design.ts'

export async function checkDesignFixtures(browser) {
  const page = await browser.newPage()
  try {
    const html = '<button>One</button><button>Two</button>'
    const cases = [
      [html, ''],
      [
        '<div style="overflow:auto;height:42px"><div style="margin-top:200px"><button>A</button><button style="margin-left:-18px">B</button></div></div>',
        'overlapping targets',
      ],
      [
        '<button>Above</button><div style="overflow:auto;height:42px"><button style="position:relative;top:-32px">Outside</button></div>',
        '',
      ],
      [
        '<div style="overflow:auto;height:42px"><button>A</button><button style="margin-left:-18px">B</button></div>',
        'overlapping targets',
      ],
      [
        '<button class="bg-primary-strong" data-slot="button">One</button><button class="bg-primary-strong" data-slot="button">Two</button>',
        'multiple primary actions',
      ],
      [
        '<button data-primary-action>One</button><a class="bg-primary-strong" href="/create" style="display:inline-block;padding:10px">Two</a>',
        'multiple primary actions',
      ],
      [
        '<button data-primary-action>Save</button><button aria-pressed="true" class="bg-primary-strong">Filter</button>',
        '',
      ],
      ['<span role="button" tabindex="0">X</span>', 'small target'],
      ['<input style="font-size:11px;height:32px" value="Tiny">', 'small type'],
      ['<textarea placeholder="Type" style="font-size:11px"></textarea>', 'small type'],
      ['<div style="overflow:hidden;width:40px"><button>Clipped</button></div>', 'clipped target'],
      [
        '<button>A</button><input aria-hidden="true" tabindex="-1" style="position:fixed;left:8px;top:8px;clip-path:inset(50%)">',
        '',
      ],
      [
        '<button>A</button><button aria-hidden="true" style="margin-left:-20px">B</button>',
        'overlapping targets',
      ],
      ['<span style="font-size:11px">Tiny</span>', 'small type'],
      ['<button style="width:20px"></button>', 'small target'],
      ['<button>A</button><button style="margin-left:-16px">B</button>', 'overlapping targets'],
      [
        '<button data-primary-action>One</button><button data-primary-action>Two</button>',
        'multiple primary actions',
      ],
      [
        '<button data-primary-action>One</button><button data-primary-action hidden>Two</button>',
        '',
      ],
      ['<p>A sentence with <a href="/help">a link</a> inside.</p>', ''],
      [
        '<button style="visibility:hidden">Hidden</button><span hidden style="font-size:9px">Hidden</span>',
        '',
      ],
    ]
    for (const [markup, expected] of cases) {
      await page.setContent(
        '<style>button{width:80px;height:32px}</style><main>' + markup + '</main>',
      )
      const findings = await page.locator('main').evaluate(inspectDesign)
      if (expected)
        assert(
          findings.some((issue) => issue.startsWith(expected)),
          expected + ' was not reported',
        )
      else assert.deepEqual(findings, [])
    }
    console.log(cases.length + ' browser layout fixtures passed')
  } finally {
    await page.close()
  }
}
