import { createHash } from 'node:crypto'
import { lstatSync, readFileSync } from 'node:fs'
import { join } from 'node:path'

export function documentViewers(root, env) {
  function available(name, option) {
    if (env.DOCUMENT_EDITOR_BUILD === 'off' || (option && option !== 'true')) return 'false'
    try {
      const pin = JSON.parse(readFileSync(join(root, 'src/lib/api', name + '-engine.json'), 'utf8'))
      const script = join(root, 'public/document-engines', pin.build, name + '.js')
      if (!lstatSync(script).isFile()) return 'false'
      const hash = createHash('sha256').update(readFileSync(script)).digest('hex')
      if (hash === pin.script) return 'true'
    } catch (error) {
      if (error.code === 'ENOENT' && !option) return 'false'
    }
    console.warn('Using built-in preview. Could not verify document viewer', name)
    return 'false'
  }

  return {
    NEXT_PUBLIC_MOLDY_WORD: available('word', env.NEXT_PUBLIC_MOLDY_WORD),
    NEXT_PUBLIC_MOLDY_SLIDES: available('slides', env.NEXT_PUBLIC_MOLDY_SLIDES),
    NEXT_PUBLIC_MOLDY_CHART: available('chart', env.NEXT_PUBLIC_MOLDY_CHART),
  }
}
