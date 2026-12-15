const systemSkills: Record<string, { name: string; description: string }> = {
  'verified-document': {
    name: 'Verified Document',
    description: 'Create and verify Word, Excel, PowerPoint or Hangul files.',
  },
  'markdown-document': {
    name: 'Markdown Document',
    description: 'Create a downloadable Markdown document from a finished draft.',
  },
  'docx-document': {
    name: 'DOCX Document',
    description: 'Generate DOCX report artifacts from structured content.',
  },
  'xlsx-spreadsheet': {
    name: 'XLSX Spreadsheet',
    description: 'Generate XLSX workbook artifacts from structured sheet data.',
  },
  'pptx-presentation': {
    name: 'PPTX Presentation',
    description: 'Generate PPTX presentation artifacts from structured deck content.',
  },
  'patent-hwpx-generator': {
    name: 'Korean Patent HWPX Generator',
    description: 'Generate Korean patent-style HWPX artifacts from structured invention data.',
  },
  openwiki: {
    name: 'OpenWiki',
    description: 'Generate and maintain an OpenWiki documentation site for a git repository.',
  },
  'deep-research': {
    name: 'Deep Research',
    description: 'Conduct multi-step, citation-backed research with approved search providers.',
  },
  'image-generation': {
    name: 'Image Generation',
    description: 'Generate images through a user-provided OpenAI-compatible endpoint.',
  },
}
const presets: Record<string, string> = {
  github: 'Access GitHub repositories, issues, and pull requests',
  linear: 'Access Linear issues, projects, and teams',
  jira: "Access Jira, Confluence, Compass, and Jira Service Management through Atlassian's official Rovo MCP server",
  'atlassian-rovo':
    "Access Jira, Confluence, Compass, and Jira Service Management through Atlassian's official Rovo MCP server",
  slack: 'Read messages, send DMs, manage channels',
  notion: 'Access Notion pages, databases, and search',
}
type Translate = (key: string) => string
export function marketCopy(
  item: {
    resource_type: string
    is_system: boolean
    slug: string
    name: string
    description: string | null
  },
  t: Translate,
) {
  const original = Object.hasOwn(systemSkills, item.slug) && systemSkills[item.slug]
  if (
    !item.is_system ||
    item.resource_type !== 'skill' ||
    !original ||
    original.name !== item.name ||
    original.description !== item.description
  )
    return { name: item.name, description: item.description }
  return {
    name: t(`builtins.${item.slug}.name`),
    description: t(`builtins.${item.slug}.description`),
  }
}
export function presetCopy(entry: { key: string; description?: string | null }, t: Translate) {
  return Object.hasOwn(presets, entry.key) && entry.description === presets[entry.key]
    ? t(`presets.${entry.key}`)
    : entry.description
}
