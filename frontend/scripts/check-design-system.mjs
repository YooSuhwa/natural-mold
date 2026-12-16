import assert from 'node:assert/strict'
import { readdir, readFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { findJsxDesignIssues } from './design/jsx-guards.mjs'
import { legacyIconButtons } from './design/legacy-icon-buttons.mjs'

export { findJsxDesignIssues }

const SCANNED_EXTENSIONS = new Set(['.css', '.ts', '.tsx'])

const SKIP_PATH_PARTS = new Set([
  '.next',
  'coverage',
  'e2e',
  'messages',
  'node_modules',
  'test-results',
  'tests',
])

const SKIP_FILE_PATTERNS = [/\.test\.[cm]?[tj]sx?$/, /\.spec\.[cm]?[tj]sx?$/]

const SURFACE_CLASS_TOKEN_RE = /(?<![A-Za-z0-9_-])(?:moldy-card|moldy-panel)(?![A-Za-z0-9_-])/
const MOLDY_CARD_CLASS_TOKEN_RE = /(?<![A-Za-z0-9_-])moldy-card(?![A-Za-z0-9_-])/

const CONTRAST_RULES = [
  {
    id: 'danger-text-contrast',
    pattern:
      /\b(?:bg-destructive\/\d+[^'"\x60<>]*?\btext-destructive\b|text-destructive\b[^'"\x60<>]*?\bbg-destructive\/\d+)/g,
    message: 'pair text-status-danger-text with bg-status-danger-bg for destructive actions',
  },
  {
    id: 'primary-text-contrast',
    pattern: /(?<![\w-])text-primary-strong(?![\w-])/g,
    message: 'use text-primary-strong-text for standalone foregrounds',
  },
  {
    id: 'focus-ring-contrast',
    pattern:
      /(?<![\w-])(?:ring-(?:ring|sidebar-ring)|outline-ring|(?:focus(?:-visible|-within)?|aria-invalid):ring-destructive)\//g,
    message: 'use an opaque focus ring in both color schemes',
  },
]

const SYSTEM_RULES = [
  {
    id: 'unregistered-utility',
    pattern:
      /\b(?:rounded(?:-[trblse]{1,2})?-(?:\[[^\]]+\]|[3-9]xl)|text-(?:[4-9]xl|xxs)|shadow-(?:xs|2xs|inner)|(?:bg|text|border|ring|outline|fill|stroke|from|via|to)-(?:white|black))\b|\brounded(?:-[trblse]{1,2})?-\[[^\]]+\]/g,
    message: 'choose a registered color, type size, radius or elevation',
  },
  {
    id: 'raw-color-utility',
    pattern:
      /\b(?:bg|text|border|ring|outline|fill|stroke|from|via|to|decoration|shadow)-\[(?:color:)?(?:#|(?:rgba?|hsla?|oklch|oklab|lab|lch|color)\()/gi,
    message: 'map literal colors into the shared theme',
  },
  {
    id: 'focus-ring-disabled',
    pattern: /\bfocus(?:-visible|-within)?:!?ring-0\b/g,
    message: 'keep keyboard focus visible on every interactive surface',
  },
  {
    id: 'off-scale-font',
    pattern: /\bfont-size\s*:\s*[.\d]+(?:px|rem)\b/g,
    message: 'reference the shared type scale in CSS',
  },
]

const ZERO_TOLERANCE_RULES = [
  {
    id: 'large-radius-utility',
    pattern: /\brounded-(?:xl|2xl|3xl)\b/g,
    message: 'use a Moldy surface/radius class instead of page-local large radius utilities',
  },
  {
    id: 'shadow-utility',
    pattern: /\bshadow-(?:sm|md|lg|xl|2xl)\b|shadow-\[[^\]]+\]/g,
    message: 'use a Moldy elevation class/token instead of page-local shadow utilities',
  },
  {
    id: 'raw-hex-utility',
    pattern: /\b(?:bg|text|border|from|via|to|ring|fill|stroke)-\[#/g,
    message: 'map raw hex color utilities into Moldy semantic tokens',
  },
  {
    id: 'direct-palette-utility',
    pattern:
      /\b(?:bg|text|border|ring|fill|stroke|from|via|to)-(?:slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-[0-9]{2,3}(?:\/[0-9]{1,3})?\b/g,
    message: 'use Moldy semantic color tokens/status classes instead of direct palette utilities',
  },
  {
    id: 'resource-tone-background',
    pattern: /\bbg-\[var\(--moldy-(?:mint|sky|violet|amber|rose)\)\]/g,
    message:
      'use neutral resource cards; keep tone colors to icons, dots, status signals, and interaction states',
  },
  {
    id: 'arbitrary-spacing-utility',
    pattern: /!?\b-?(?:gap|p|px|py|pt|pr|pb|pl|m|mx|my|mt|mr|mb|ml)-\[[^\]]+\]/g,
    message: 'use Tailwind spacing scale tokens or a Moldy component spacing API',
  },
  {
    id: 'arbitrary-icon-size',
    pattern: /!?\bsize-\[[^\]]+\]/g,
    message: 'use Tailwind size scale tokens or a shared icon/button size primitive',
  },
  {
    id: 'arbitrary-text-class',
    pattern: /\btext-\[[^\]]+\]/g,
    message: 'use Moldy typography classes or Tailwind text scale tokens',
  },
  {
    id: 'outline-none',
    pattern: /\boutline-none\b/g,
    message: 'use outline-hidden plus focus-visible replacement, or a Moldy focus class',
  },
  {
    id: 'transition-all',
    pattern: /\btransition-all\b/g,
    message: 'list transition properties explicitly',
  },
]

const legacyReview = {
  owner: 'Frontend design system maintainers',
  expires: '2027-03-31',
  removeWhen:
    'Replace the listed layout, drawing or geometry with a shared primitive, or remove the feature.',
}

export function validateException(entry, today = new Date().toISOString().slice(0, 10)) {
  for (const field of ['reason', 'owner', 'removeWhen']) {
    assert(typeof entry[field] === 'string' && entry[field].trim(), 'Missing exception ' + field)
  }
  const paths = entry.paths ?? [entry.filePath]
  assert(Array.isArray(paths) && paths.length > 0)
  for (const file of paths) {
    assert(
      /^src\/.+\.(tsx?|css)$/.test(file) && !/[*?\\]|\.\./.test(file),
      'Invalid exception file ' + file,
    )
  }
  const date = entry.expires
  assert(
    /^\d{4}-\d{2}-\d{2}$/.test(date) && new Date(date).toISOString().slice(0, 10) === date,
    'Invalid expiry for ' + paths.join(', '),
  )
  assert(date >= today, 'Expired exception for ' + paths.join(', ') + ' (' + entry.owner + ')')
}

const ARBITRARY_LAYOUT_ALLOWLIST = [
  {
    ...legacyReview,
    filePath: 'src/app/dashboard-page-client.tsx',
    tokenPattern: /^grid-cols-\[1\.4fr_1fr\]$/,
    reason: 'dashboard primary/secondary metric balance',
  },
  {
    ...legacyReview,
    filePath: 'src/app/agents/[agentId]/conversations/[conversationId]/traces/page.tsx',
    tokenPattern: /^h-\[calc\(100vh-12rem\)\]$/,
    reason: 'trace route loading skeleton fills remaining viewport height',
  },
  {
    ...legacyReview,
    filePath: 'src/app/agents/[agentId]/settings/page.tsx',
    tokenPattern: /^min-h-\[420px\]$/,
    reason: 'settings form route keeps a stable editor shell floor',
  },
  {
    ...legacyReview,
    filePath: 'src/app/agents/[agentId]/visual-settings/page.tsx',
    tokenPattern: /^h-\[calc\(100vh-10rem\)\]$/,
    reason: 'visual builder loading skeleton fills remaining viewport height',
  },
  {
    ...legacyReview,
    filePath: 'src/app/agents/new/manual/page.tsx',
    tokenPattern: /^(?:h-\[calc\(100vh-10rem\)\]|min-h-\[420px\])$/,
    reason: 'manual builder route keeps a stable editor shell floor',
  },
  {
    ...legacyReview,
    filePath: 'src/app/marketplace/[item-id]/_components/marketplace-detail-cards.tsx',
    tokenPattern: /^grid-cols-\[120px_1fr\]$/,
    reason: 'marketplace metadata label/value grid',
  },
  {
    ...legacyReview,
    filePath: 'src/app/settings/_components/audit-events-content.tsx',
    tokenPattern:
      /^grid-cols-\[(?:minmax\(0,1fr\)_180px_150px|minmax\(0,1fr\)_340px|170px_minmax\(0,1fr\)_160px|96px_minmax\(0,1fr\))\]$/,
    reason: 'audit event rows use table-like responsive columns',
  },
  {
    ...legacyReview,
    filePath: 'src/app/settings/loading.tsx',
    tokenPattern: /^grid-cols-\[minmax\(0,1fr\)_280px\]$/,
    reason: 'settings skeleton mirrors the settings navigation rail layout',
  },
  {
    ...legacyReview,
    filePath: 'src/app/settings/page.tsx',
    tokenPattern: /^grid-cols-\[minmax\(0,1fr\)_280px\]$/,
    reason: 'settings layout keeps a fixed secondary navigation rail',
  },
  {
    ...legacyReview,
    filePath: 'src/app/settings/usage/page.tsx',
    tokenPattern: /^max-h-\[420px\]$/,
    reason: 'usage table scroll viewport',
  },
  {
    ...legacyReview,
    filePath: 'src/app/shared/[shareId]/page.tsx',
    tokenPattern: /^max-w-\[85%\]$/,
    reason: 'shared transcript bubble width ratio',
  },
  {
    ...legacyReview,
    filePath: 'src/components/agent-prism/SpanCard/SpanCardConnector.tsx',
    tokenPattern: /^h-\[7px\]$/,
    reason: 'trace connector pixel alignment',
  },
  {
    ...legacyReview,
    filePath: 'src/components/agent-prism/TraceViewer/TraceViewer.tsx',
    tokenPattern: /^h-\[calc\(100vh-50px\)\]$/,
    reason: 'trace viewer fills viewport below its toolbar',
  },
  {
    ...legacyReview,
    filePath: 'src/components/agent/sub-agents-dialog.tsx',
    tokenPattern: /^(?:h|max-h)-\[60vh\]$/,
    reason: 'dual-column picker uses viewport-bound scroll regions',
  },
  {
    ...legacyReview,
    filePath: 'src/components/agent/visual-settings/dialogs/middlewares-dialog.tsx',
    tokenPattern: /^(?:h|max-h)-\[60vh\]$/,
    reason: 'visual builder picker uses viewport-bound scroll regions',
  },
  {
    ...legacyReview,
    filePath: 'src/components/agent/visual-settings/dialogs/tools-skills-current-column.tsx',
    tokenPattern: /^(?:h|max-h)-\[60vh\]$/,
    reason: 'visual builder current-item column uses viewport-bound scroll regions',
  },
  {
    ...legacyReview,
    filePath: 'src/components/agent/visual-settings/nodes/agent-node.tsx',
    tokenPattern: /^h-\[600px\]$/,
    reason: 'React Flow agent detail pane needs a stable inspection height',
  },
  {
    ...legacyReview,
    filePath: 'src/components/artifacts/artifact-library-content.tsx',
    tokenPattern:
      /^(?:grid-cols-\[minmax\(360px,0\.95fr\)_minmax\(420px,1\.05fr\)\]|min-h-\[420px\]|max-h-\[(?:640|680)px\])$/,
    reason: 'artifact library master/detail panes need bounded inspection areas',
  },
  {
    ...legacyReview,
    filePath: 'src/components/artifacts/artifact-library-filters.tsx',
    tokenPattern: /^grid-cols-\[minmax\(220px,1fr\)_160px_180px_150px_150px\]$/,
    reason: 'artifact filter controls keep scan-friendly column widths',
  },
  {
    ...legacyReview,
    filePath: 'src/components/auth/UserMenu.tsx',
    tokenPattern: /^w-\[--anchor-width\]$/,
    reason: 'dropdown content follows the trigger width CSS variable',
  },
  {
    ...legacyReview,
    filePath: 'src/components/chat/assistant-thread-message-renderers.tsx',
    tokenPattern: /^max-w-\[80%\]$/,
    reason: 'chat message bubbles use a transcript column ratio',
  },
  {
    ...legacyReview,
    filePath: 'src/components/chat/builder-overrides.tsx',
    tokenPattern: /^max-w-\[72%\]$/,
    reason: 'builder override bubbles use a narrower transcript ratio',
  },
  {
    ...legacyReview,
    filePath: 'src/components/chat/chat-image.tsx',
    tokenPattern:
      /^(?:(?:h|max-h)-\[calc\(100vh-2rem\)\]|(?:w|max-w)-\[calc\(100vw-2rem\)\]|w-\[min\(calc\(100vw-2rem\),1200px\)\])$/,
    reason: 'fullscreen image preview is viewport-clamped',
  },
  {
    ...legacyReview,
    paths: [
      'src/components/chat/artifacts/providers/code-preview.tsx',
      'src/components/chat/artifacts/providers/docx-preview.tsx',
      'src/components/chat/artifacts/providers/html-preview.tsx',
      'src/components/chat/artifacts/providers/hwp-preview.tsx',
      'src/components/chat/artifacts/providers/image-preview.tsx',
      'src/components/chat/artifacts/providers/json-data-preview.tsx',
      'src/components/chat/artifacts/providers/media-preview.tsx',
      'src/components/chat/artifacts/providers/pdf-preview.tsx',
      'src/components/chat/artifacts/providers/structured-data-preview.tsx',
      'src/components/chat/artifacts/providers/structured-value-tree.tsx',
      'src/components/chat/artifacts/providers/table-data-preview.tsx',
      'src/components/chat/artifacts/providers/text-preview.tsx',
      'src/components/chat/artifacts/providers/xlsx-preview.tsx',
    ],
    tokenPattern: /^(?:(?:h|max-h)-\[(?:520|620)px\]|w-\[(?:125|150)%\])$/,
    reason: 'artifact previews use bounded inspection panes and zoom widths',
  },
  {
    ...legacyReview,
    filePath: 'src/components/chat/independent-job-panel.tsx',
    tokenPattern: /^max-h-\[50vh\]$/,
    reason: 'task approval cards are viewport-clamped so the composer stays on screen',
  },
  {
    ...legacyReview,
    filePath: 'src/components/chat/right-rail/tool-result-panel-content.tsx',
    tokenPattern: /^max-h-\[60vh\]$/,
    reason: 'tool output preview is viewport-clamped',
  },
  {
    ...legacyReview,
    filePath: 'src/components/chat/tool-ui/memory-tool-ui.tsx',
    tokenPattern: /^max-w-\[min\(34rem,54vw\)\]$/,
    reason: 'memory item content truncates at a responsive formula',
  },
  {
    ...legacyReview,
    filePath: 'src/components/chat/trace-debugger-view.tsx',
    tokenPattern: /^grid-cols-\[280px_minmax\(420px,1fr\)_minmax\(360px,42%\)\]$/,
    reason: 'trace debugger uses a fixed three-pane inspection grid',
  },
  {
    ...legacyReview,
    filePath: 'src/components/credential/credential-create-modal.tsx',
    tokenPattern: /^max-h-\[40vh\]$/,
    reason: 'credential field list is viewport-clamped inside a modal',
  },
  {
    ...legacyReview,
    filePath: 'src/features/schedules/components/schedule-form.tsx',
    tokenPattern: /^grid-cols-\[minmax\(0,0\.9fr\)_minmax\(0,1\.1fr\)\]$/,
    reason: 'schedule form keeps primary settings and review panels balanced',
  },
  {
    ...legacyReview,
    filePath: 'src/lib/design-tokens.ts',
    tokenPattern:
      /^(?:w-\[(?:400|560|720|920|1080)px\]|h-\[(?:480|640|760)px\]|max-h-\[calc\(100vh-4rem\)\])$/,
    reason: 'dialog dimensions are centralized design tokens consumed by DialogShell',
  },
  {
    ...legacyReview,
    filePath: 'src/components/model/model-discover-panel.tsx',
    tokenPattern: /^max-h-\[44vh\]$/,
    reason: 'model discovery list is viewport-clamped',
  },
  {
    ...legacyReview,
    filePath: 'src/components/shared/dialog-shell.tsx',
    tokenPattern: /^max-w-\[calc\(100%-2rem\)\]$/,
    reason: 'mobile dialogs keep a calculated viewport gutter',
  },
  {
    ...legacyReview,
    filePath: 'src/components/skill/skill-detail-text-editor.tsx',
    tokenPattern: /^min-h-\[400px\]$/,
    reason: 'text skill editor keeps a minimum writing area',
  },
  {
    ...legacyReview,
    filePath: 'src/components/skill/skill-evaluation-tab.tsx',
    tokenPattern: /^grid-cols-\[minmax\(0,0\.9fr\)_minmax\(20rem,1fr\)\]$/,
    reason: 'skill evaluation keeps form/result split panes',
  },
  {
    ...legacyReview,
    filePath: 'src/components/skill/skill-file-editor-pane.tsx',
    tokenPattern: /^max-h-\[420px\]$/,
    reason: 'package image preview is capped inside the editor pane',
  },
  {
    ...legacyReview,
    filePath: 'src/components/skill/skill-history-tab.tsx',
    tokenPattern: /^grid-cols-\[minmax\(0,1fr\)_minmax\(18rem,0\.85fr\)\]$/,
    reason: 'skill history keeps version/detail split panes',
  },
]

const POSITIONING_UTILITY_ALLOWLIST = [
  {
    ...legacyReview,
    filePath: 'src/app/shared/[shareId]/page.tsx',
    rulePattern: /^high-z-index-utility$/,
    context: /sticky top-0 z-40/,
    reason: 'shared transcript header must stay above the scrollable conversation',
  },
  {
    ...legacyReview,
    filePath: 'src/features/schedules/components/schedule-form.tsx',
    rulePattern: /^absolute-overlay-utility$/,
    context: /moldy-popover absolute left-0 right-0 top-full z-20/,
    reason: 'schedule form timezone picker is an anchored popover',
  },
  {
    ...legacyReview,
    filePath: 'src/app/agents/[agentId]/settings/_components/right-panel/settings-panel.tsx',
    rulePattern: /^absolute-overlay-utility$/,
    context: /absolute inset-0 flex items-center justify-center/,
    reason: 'right-panel save overlay is scoped to its rounded button',
  },
  {
    ...legacyReview,
    filePath: 'src/components/agent-prism/DetailsView/DetailsViewContentViewer.tsx',
    rulePattern: /^absolute-overlay-utility$/,
    context: /absolute right-1\.5 top-1\.5 z-10/,
    reason: 'Agent Prism raw data copy action floats inside the code viewer',
  },
  {
    ...legacyReview,
    paths: [
      'src/components/agent-prism/SpanCard/SpanCard.tsx',
      'src/components/agent-prism/SpanCard/SpanCardConnector.tsx',
      'src/components/agent-prism/SpanCard/SpanCardTimeline.tsx',
    ],
    rulePattern: /^absolute-overlay-utility$/,
    context: /absolute/,
    reason: 'Agent Prism trace connectors and timeline markers require absolute positioning',
  },
  {
    ...legacyReview,
    filePath: 'src/components/chat/chat-image.tsx',
    rulePattern: /^absolute-overlay-utility$/,
    context: /!loaded && 'absolute inset-0 opacity-0'/,
    reason: 'image preview keeps unloaded image out of layout flow',
  },
  {
    ...legacyReview,
    filePath: 'src/components/chat/right-rail/chat-right-rail.tsx',
    rulePattern: /^(?:absolute-overlay-utility|fixed-overlay-utility|high-z-index-utility)$/,
    context:
      /(?:fixed inset-0 z-40|absolute inset-0|absolute inset-y-0 left-0 z-20|moldy-side-panel moldy-right-rail-mobile absolute inset-y-0 right-0)/,
    reason: 'chat right rail owns its resize handle and mobile modal layer',
  },
  {
    ...legacyReview,
    filePath: 'src/components/agent/assistant-side-chat-provider.tsx',
    rulePattern: /^absolute-overlay-utility$/,
    context: /moldy-side-panel absolute inset-y-0 right-0/,
    reason: 'assistant side chat is a non-modal app-shell overlay below the 2xl inline breakpoint',
  },
]

const TYPOGRAPHY_UTILITY_ALLOWLIST = [
  {
    ...legacyReview,
    filePath: 'src/components/agent-prism/SpanCard/SpanCard.tsx',
    rulePattern: /^arbitrary-typography-utility$/,
    context: /text-agentprism-foreground max-w-32 truncate text-sm leading-\[14px\]/,
    reason: 'Agent Prism trace title line-height is tied to compact span-card geometry',
  },
]

const INLINE_SVG_ALLOWLIST = [
  {
    ...legacyReview,
    filePath: 'src/components/auth/OfficeSproutPortrait.tsx',
    reason: 'first-party layered login mascot with independently posed hands and eyes',
  },
  {
    ...legacyReview,
    filePath: 'src/components/shared/health-history-chart.tsx',
    reason: 'data-driven health history chart',
  },
  {
    ...legacyReview,
    filePath: 'src/components/usage/spend-line-chart.tsx',
    reason: 'data-driven usage spend line chart',
  },
  {
    ...legacyReview,
    filePath: 'src/components/chat/context-window-gauge.tsx',
    reason: 'data-driven context-window progress ring (SVG donut)',
  },
  {
    ...legacyReview,
    filePath: 'src/components/agent-prism/BrandLogo.tsx',
    reason: 'vendor/brand logos without lucide equivalents',
  },
]

const STYLE_ATTRIBUTE_ALLOWLIST = [
  {
    owner: 'Document viewer maintainers',
    expires: '2027-03-31',
    removeWhen: 'Replace when the shared workbook viewer supports cell formatting.',
    filePath: 'src/components/chat/artifacts/providers/xlsx-preview.tsx',
    reason:
      'Workbook cells use source alignment, clamped sizes, colors and available adjacent width.',
    context:
      /^style=\{(?:cell\?\.style|cell\.overflowStyle|\{ minWidth: activeSheet\.widths\?\.\[i\] \})\}/,
  },
  {
    ...legacyReview,
    filePath: 'src/components/chat/context/document-evidence.tsx',
    reason: 'OCR line coordinates as percentages of the source image',
    context:
      /^style=\{\{\s*left: box\.x \+ '%',\s*top: box\.y \+ '%',\s*width: box\.w \+ '%',\s*height: box\.h \+ '%',?\s*\}\}/,
  },
  {
    ...legacyReview,
    filePath: 'src/features/workflows/components/workflow-node.tsx',
    reason: 'React Flow exit handles spread by exit count (a switch has up to eleven exits)',
    context:
      /style=\{exits\.length >= 2 \? \{ left: `\$\{handleLeft\(index, exits\.length\)\}%` \} : undefined\}/,
  },
  {
    ...legacyReview,
    filePath: 'src/features/workflows/components/workflow-loop-edge.tsx',
    reason: 'React Flow edge label position (EdgeLabelRenderer requires a transform)',
    context:
      /style=\{\{\s*transform:\s*`translate\(-50%, -50%\) translate\(\$\{lane\}px, \$\{labelY\}px\)`\s*\}\}/,
  },
  {
    ...legacyReview,
    filePath: 'src/features/workflows/components/workflow-edge.tsx',
    reason: 'React Flow edge label position (EdgeLabelRenderer requires a transform)',
    context:
      /style=\{\{\s*transform:\s*`translate\(-50%, -50%\) translate\(\$\{labelX\}px, \$\{labelY\}px\)`\s*\}\}/,
  },
  {
    ...legacyReview,
    filePath: 'src/components/skill/skill-package-tree.tsx',
    reason: 'tree depth indentation',
    context: /style=\{\{\s*paddingLeft:\s*depth \* 12 \+ 4\s*\}\}/,
  },
  {
    ...legacyReview,
    filePath: 'src/components/chat/markdown-code-highlighter.tsx',
    reason: 'react-syntax-highlighter theme object',
    context: /style=\{oneDark\}/,
  },
  {
    ...legacyReview,
    filePath: 'src/components/usage/spend-bar-chart.tsx',
    reason: 'data-driven bar width',
    context: /style=\{\{\s*width:\s*`\$\{widthPct\}%`\s*\}\}/,
  },
  {
    ...legacyReview,
    filePath: 'src/components/skill/skill-metric-bar-list.tsx',
    reason: 'data-driven bar width (skill A/B benchmark + version pass-rate bars)',
    context: /style=\{\{\s*width:\s*`\$\{widthPct\}%`\s*\}\}/,
  },
  {
    ...legacyReview,
    filePath: 'src/components/chat/context-window-gauge.tsx',
    reason: 'SVG ring stroke-dashoffset for context-window progress ratio',
    context: /style=\{\{\s*strokeDashoffset\s*\}\}/,
  },
  {
    ...legacyReview,
    filePath: 'src/components/shared/resource-layout.tsx',
    reason: 'resource grid column width API',
    context: /style=\{\{[\s\S]{0,180}gridTemplateColumns:/,
  },
  {
    ...legacyReview,
    filePath: 'src/components/agent-prism/SpanCard/SpanCard.tsx',
    reason: 'Agent Prism trace grid layout',
    context: /style=\{\{[\s\S]{0,240}gridTemplateColumns/,
  },
  {
    ...legacyReview,
    filePath: 'src/components/agent-prism/SpanCard/SpanCard.tsx',
    reason: 'Agent Prism trace content width',
    context: /style=\{\{[\s\S]{0,240}contentWidth/,
  },
  {
    ...legacyReview,
    filePath: 'src/components/agent-prism/SpanCard/SpanCardTimeline.tsx',
    reason: 'Agent Prism timeline percentages',
    context: /style=\{\{[\s\S]{0,260}startPercent[\s\S]{0,260}widthPercent/,
  },
  {
    ...legacyReview,
    filePath: 'src/components/chat/tool-ui/phase-timeline-ui.tsx',
    reason: 'data-driven phase progress ratio',
    context: /style=\{phaseStyle\}/,
  },
  {
    ...legacyReview,
    filePath: 'src/components/chat/right-rail/chat-right-rail.tsx',
    reason: 'dynamic chat right rail width CSS variables',
    context: /style=\{rightRailStyle\}/,
  },
]

function normalizePath(filePath) {
  return filePath.split(path.sep).join('/')
}

function shouldScanPath(filePath) {
  const normalized = normalizePath(filePath)
  const parts = normalized.split('/')
  if (parts.some((part) => SKIP_PATH_PARTS.has(part))) return false
  if (!SCANNED_EXTENSIONS.has(path.extname(normalized))) return false
  if (SKIP_FILE_PATTERNS.some((pattern) => pattern.test(normalized))) return false
  return true
}

function lineNumberAt(source, index) {
  let line = 1
  for (let i = 0; i < index; i += 1) {
    if (source.charCodeAt(i) === 10) line += 1
  }
  return line
}

async function collectFiles(rootDir) {
  const out = []

  async function walk(dir) {
    const entries = await readdir(dir, { withFileTypes: true })
    for (const entry of entries) {
      const fullPath = path.join(dir, entry.name)
      if (entry.isDirectory()) {
        if (!SKIP_PATH_PARTS.has(entry.name)) await walk(fullPath)
        continue
      }
      if (shouldScanPath(fullPath)) out.push(fullPath)
    }
  }

  await walk(rootDir)
  return out
}

function compactSnippet(source, index) {
  return source
    .slice(index, index + 160)
    .replace(/\s+/g, ' ')
    .trim()
}

function isAllowedStyleAttribute(filePath, source, index) {
  const context = source.slice(index, index + 520)
  return STYLE_ATTRIBUTE_ALLOWLIST.some(
    (entry) => entry.filePath === filePath && entry.context.test(context),
  )
}

function findRuleIssues(source, filePath, rules) {
  const issues = []
  for (const rule of rules) {
    for (const match of source.matchAll(rule.pattern)) {
      issues.push({
        filePath,
        line: lineNumberAt(source, match.index ?? 0),
        rule: rule.id,
        message: rule.message,
        snippet: compactSnippet(source, match.index ?? 0),
      })
    }
  }
  return issues
}

function findInlineStyleIssues(source, filePath) {
  const issues = []
  const styleAttributeRe = /\bstyle\s*=\s*\{/g

  for (const match of source.matchAll(styleAttributeRe)) {
    const index = match.index ?? 0
    if (isAllowedStyleAttribute(filePath, source, index)) continue
    issues.push({
      filePath,
      line: lineNumberAt(source, index),
      rule: 'inline-style',
      message: 'move visual styling into Moldy classes, or add a narrow allowlist entry',
      snippet: compactSnippet(source, index),
    })
  }

  return issues
}

function isAllowedArbitraryLayoutUtility(filePath, token) {
  const normalizedToken = token.replace(/^!/, '')

  return ARBITRARY_LAYOUT_ALLOWLIST.some((entry) => {
    const pathMatches =
      'filePath' in entry ? entry.filePath === filePath : entry.paths.includes(filePath)
    return pathMatches && entry.tokenPattern.test(normalizedToken)
  })
}

function findArbitraryLayoutIssues(source, filePath) {
  const issues = []
  const layoutUtilityRe = /!?\b(?:w|h|min-w|min-h|max-w|max-h|grid-cols|grid-rows)-\[[^\]]+\]/g

  for (const match of source.matchAll(layoutUtilityRe)) {
    const index = match.index ?? 0
    const token = match[0]
    if (isAllowedArbitraryLayoutUtility(filePath, token)) continue
    issues.push({
      filePath,
      line: lineNumberAt(source, index),
      rule: 'arbitrary-layout-utility',
      message: 'use Tailwind scale tokens, a Moldy layout API, or a documented narrow exception',
      snippet: compactSnippet(source, index),
    })
  }

  return issues
}

function isAllowedPositioningUtility(filePath, rule, source, index) {
  const context = source.slice(Math.max(0, index - 180), index + 260)

  return POSITIONING_UTILITY_ALLOWLIST.some((entry) => {
    const pathMatches =
      'filePath' in entry ? entry.filePath === filePath : entry.paths.includes(filePath)
    return pathMatches && entry.rulePattern.test(rule) && entry.context.test(context)
  })
}

function findPositioningIssues(source, filePath) {
  if (path.extname(filePath) === '.css') return []

  const issues = []
  const rules = [
    {
      id: 'high-z-index-utility',
      pattern: /\bz-\[[^\]]+\]|\bz-(?:40|50|[6-9][0-9]|[1-9][0-9]{2,})\b/g,
      message: 'use a documented overlay/stacking primitive instead of high or arbitrary z-index',
    },
    {
      id: 'fixed-overlay-utility',
      pattern: /\bfixed\b(?=[^'"`<>]{0,120}\binset-)/g,
      message: 'keep fixed viewport layers in shared overlay primitives or documented exceptions',
    },
    {
      id: 'absolute-overlay-utility',
      pattern: /\babsolute\b(?=[^'"`<>]{0,140}\b(?:inset-0|z-\d+|z-\[[^\]]+\]))/g,
      message:
        'keep absolute overlays/stacking contexts in shared primitives or documented exceptions',
    },
  ]

  for (const rule of rules) {
    for (const match of source.matchAll(rule.pattern)) {
      const index = match.index ?? 0
      if (isAllowedPositioningUtility(filePath, rule.id, source, index)) continue
      issues.push({
        filePath,
        line: lineNumberAt(source, index),
        rule: rule.id,
        message: rule.message,
        snippet: compactSnippet(source, index),
      })
    }
  }

  return issues
}

function isAllowedTypographyUtility(filePath, rule, source, index) {
  const context = source.slice(Math.max(0, index - 160), index + 220)

  return TYPOGRAPHY_UTILITY_ALLOWLIST.some(
    (entry) =>
      entry.filePath === filePath && entry.rulePattern.test(rule) && entry.context.test(context),
  )
}

function findTypographyIssues(source, filePath) {
  const issues = []
  const rules = [
    {
      id: 'arbitrary-typography-utility',
      pattern: /\b(?:leading|tracking|font)-\[[^\]]+\]/g,
      message: 'use Moldy typography classes or a documented renderer/layout exception',
    },
    {
      id: 'negative-tracking-utility',
      pattern: /\btracking-(?:tight|tighter)\b/g,
      message: 'keep letter spacing at zero unless a semantic typography class owns it',
    },
  ]

  for (const rule of rules) {
    for (const match of source.matchAll(rule.pattern)) {
      const index = match.index ?? 0
      if (isAllowedTypographyUtility(filePath, rule.id, source, index)) continue
      issues.push({
        filePath,
        line: lineNumberAt(source, index),
        rule: rule.id,
        message: rule.message,
        snippet: compactSnippet(source, index),
      })
    }
  }

  return issues
}

function isAllowedInlineSvg(filePath) {
  return INLINE_SVG_ALLOWLIST.some((entry) => entry.filePath === filePath)
}

function findInlineSvgIssues(source, filePath) {
  if (!filePath.endsWith('.tsx')) return []
  if (isAllowedInlineSvg(filePath)) return []

  const issues = []
  const inlineSvgRe = /<svg\b/g

  for (const match of source.matchAll(inlineSvgRe)) {
    const index = match.index ?? 0
    issues.push({
      filePath,
      line: lineNumberAt(source, index),
      rule: 'inline-svg',
      message: 'use lucide-react or a Moldy-owned icon primitive instead of inline SVG',
      snippet: compactSnippet(source, index),
    })
  }

  return issues
}

function findCardStructureWarnings(source, filePath) {
  if (path.extname(filePath) === '.css') return []

  const warnings = []
  const sectionSurfaceRe = /<(?:section|aside)\b[^>]*className=(?:\{cn\(|["'`])[^>]*>/g

  for (const match of source.matchAll(sectionSurfaceRe)) {
    if (!SURFACE_CLASS_TOKEN_RE.test(match[0])) continue

    const index = match.index ?? 0
    warnings.push({
      filePath,
      line: lineNumberAt(source, index),
      rule: 'section-as-card',
      message: 'review whether this section should be an unframed layout or a shared panel/tool',
      snippet: compactSnippet(source, index),
    })
  }

  const cardTagRe = /<\/?Card\b[^>]*>/g
  let cardDepth = 0
  for (const match of source.matchAll(cardTagRe)) {
    const index = match.index ?? 0
    const token = match[0]
    if (token.startsWith('</')) {
      cardDepth = Math.max(0, cardDepth - 1)
      continue
    }

    if (cardDepth > 0) {
      warnings.push({
        filePath,
        line: lineNumberAt(source, index),
        rule: 'nested-card',
        message: 'review nested Card usage; prefer a single surface with internal layout',
        snippet: compactSnippet(source, index),
      })
    }

    if (!token.endsWith('/>')) cardDepth += 1
  }

  const jsxTagRe = /<\/?([A-Za-z][\w.:]*)\b[^>]*>/g
  const elementStack = []
  for (const match of source.matchAll(jsxTagRe)) {
    const index = match.index ?? 0
    const token = match[0]
    const tagName = match[1]

    if (token.startsWith('</')) {
      const openIndex = elementStack.findLastIndex((entry) => entry.tagName === tagName)
      if (openIndex >= 0) {
        elementStack.splice(openIndex)
      }
      continue
    }

    const isMoldyCardSurface = /\bclassName=/.test(token) && MOLDY_CARD_CLASS_TOKEN_RE.test(token)
    if (isMoldyCardSurface && elementStack.some((entry) => entry.isMoldyCardSurface)) {
      warnings.push({
        filePath,
        line: lineNumberAt(source, index),
        rule: 'nested-moldy-card',
        message: 'review nested moldy-card surfaces; prefer one surface with internal layout',
        snippet: compactSnippet(source, index),
      })
    }

    if (!token.endsWith('/>')) {
      elementStack.push({ tagName, isMoldyCardSurface })
    }
  }

  return warnings
}

async function findDesignSystemIssues(rootDir = path.join(process.cwd(), 'src')) {
  const files = await collectFiles(rootDir)
  const issues = []

  for (const file of files) {
    const source = await readFile(file, 'utf8')
    const filePath = normalizePath(path.relative(process.cwd(), file))
    issues.push(...findRuleIssues(source, filePath, CONTRAST_RULES))
    issues.push(...findRuleIssues(source, filePath, SYSTEM_RULES))
    const primitive = filePath.startsWith('src/components/ui/')
    const rules = primitive
      ? ZERO_TOLERANCE_RULES.filter((rule) => rule.id !== 'large-radius-utility')
      : ZERO_TOLERANCE_RULES
    issues.push(...findRuleIssues(source, filePath, rules))
    issues.push(...findJsxDesignIssues(source, filePath, legacyIconButtons))
    if (primitive) continue
    issues.push(...findArbitraryLayoutIssues(source, filePath))
    issues.push(...findPositioningIssues(source, filePath))
    issues.push(...findTypographyIssues(source, filePath))
    issues.push(...findInlineSvgIssues(source, filePath))
    issues.push(...findInlineStyleIssues(source, filePath))
  }

  return issues.sort((left, right) =>
    left.filePath === right.filePath
      ? left.line - right.line
      : left.filePath.localeCompare(right.filePath),
  )
}

export async function findDesignSystemWarnings(rootDir = path.join(process.cwd(), 'src')) {
  const files = await collectFiles(rootDir)
  const warnings = []

  for (const file of files) {
    const source = await readFile(file, 'utf8')
    const filePath = normalizePath(path.relative(path.dirname(rootDir), file))
    if (filePath.startsWith('src/components/ui/')) continue
    warnings.push(...findCardStructureWarnings(source, filePath))
  }

  return warnings.sort((left, right) =>
    left.filePath === right.filePath
      ? left.line - right.line
      : left.filePath.localeCompare(right.filePath),
  )
}

async function main() {
  for (const group of [
    legacyIconButtons,
    ARBITRARY_LAYOUT_ALLOWLIST,
    POSITIONING_UTILITY_ALLOWLIST,
    TYPOGRAPHY_UTILITY_ALLOWLIST,
    INLINE_SVG_ALLOWLIST,
    STYLE_ATTRIBUTE_ALLOWLIST,
  ]) {
    for (const entry of group) validateException(entry)
  }
  const issues = await findDesignSystemIssues()
  const warnings = await findDesignSystemWarnings()

  if (issues.length === 0) {
    console.log('Design system guard passed.')
    console.log(`Reviewed legacy icon buttons: ${legacyIconButtons.length} exact JSX exceptions.`)
    console.log(
      `Allowed inline style exceptions: ${STYLE_ATTRIBUTE_ALLOWLIST.length} documented dynamic/layout cases.`,
    )
    console.log(
      `Allowed arbitrary layout exceptions: ${ARBITRARY_LAYOUT_ALLOWLIST.length} documented runtime/layout cases.`,
    )
    console.log(
      `Allowed positioning exceptions: ${POSITIONING_UTILITY_ALLOWLIST.length} documented overlay/stacking cases.`,
    )
    console.log(
      `Allowed typography exceptions: ${TYPOGRAPHY_UTILITY_ALLOWLIST.length} documented renderer/layout cases.`,
    )
    console.log(
      `Allowed inline SVG exceptions: ${INLINE_SVG_ALLOWLIST.length} documented chart/logo cases.`,
    )
    if (warnings.length > 0) {
      console.warn(
        `Card structure review: ${warnings.length} candidate(s). The design registry enforces the per-file baseline.`,
      )
      for (const warning of warnings.slice(0, 24)) {
        console.warn(
          `${warning.filePath}:${warning.line} [${warning.rule}] ${warning.message} :: ${warning.snippet}`,
        )
      }
      if (warnings.length > 24) {
        console.warn(`...and ${warnings.length - 24} more card structure warning(s).`)
      }
    }
    return
  }

  console.error(`Found ${issues.length} design system issue(s):`)
  for (const issue of issues) {
    console.error(
      `${issue.filePath}:${issue.line} [${issue.rule}] ${issue.message} :: ${issue.snippet}`,
    )
  }
  if (warnings.length > 0) {
    console.warn(`Also found ${warnings.length} card structure warning candidate(s).`)
  }
  process.exitCode = 1
}

const currentFile = fileURLToPath(import.meta.url)
if (process.argv[1] && path.resolve(process.argv[1]) === currentFile) {
  main().catch((error) => {
    console.error(error)
    process.exitCode = 1
  })
}
