const protectedPaths = [
  /^admin\/tenants\/[^/]+\/exports\/[^/]+\/download$/,
  /^agents\/[^/]+\/image$/,
  /^artifacts\/[^/]+\/(content|download|edit-fields|versions|versions\/[^/]+\/(fields|resources)|proposals\/[^/]+(\/preview)?)$/,
  /^auth\/me\/avatar-image$/,
  /^builder\/[^/]+\/image\/[^/]+$/,
  /^conversations\/[^/]+\/(artifacts\/[^/]+\/(content|download)|working-document|files\/.+|messages\/[^/]+\/evidence|runs\/[^/]+\/documents)$/,
  /^conversations\/[^/]+\/goal\/artifacts\/[^/]+\/versions\/[^/]+\/download$/,
  /^(documents\/attachments|mcp-servers\/export|memories\/export)$/,
  /^notifications\/[^/]+\/result$/,
  /^rooms\/[^/]+\/authors\/[^/]+\/[^/]+\/avatar$/,
  /^rooms\/[^/]+\/files(\/candidates(\/[^/]+\/preview)?|\/[^/]+\/(preview|download))?$/,
  /^shares\/[^/]+(\/messages|\/artifacts(\/[^/]+(\/content|\/download)?)?)?$/,
  /^skill-builder\/[^/]+\/files\/content$/,
  /^skills\/[^/]+\/(export|content|files\/.+|revisions\/[^/]+\/files\/content)$/,
  /^uploads\/[^/]+(\/(content|metadata))?$/,
]

export function versionProtectedUrl(
  input: string,
  apiBase: string,
  variant?: 'preview' | 'original',
): string {
  const relative = input.startsWith('/') && !input.startsWith('//')
  if (!relative && !/^https?:\/\//i.test(input)) return input
  try {
    const base = new URL(apiBase === '/' ? 'http://ssr.invalid' : apiBase)
    const url = new URL(input, base)
    if (url.origin !== base.origin || url.username || url.password) return input
    const prefix = base.pathname.replace(/\/$/, '') + '/api/'
    if (!url.pathname.startsWith(prefix)) return input
    const path = url.pathname.slice(prefix.length)
    if (!protectedPaths.some((pattern) => pattern.test(path))) return input
    if (variant) url.searchParams.set('variant', variant)
    url.searchParams.set('cv', '2')
    return relative ? url.href.slice(url.origin.length) : url.href
  } catch {
    return input
  }
}
