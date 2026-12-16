import { createHash } from 'node:crypto'
import ts from 'typescript'

function attribute(element, name) {
  const attr = element.attributes.properties.find(
    (item) => ts.isJsxAttribute(item) && item.name.text === name,
  )
  const value = attr?.initializer
  return value && ts.isJsxExpression(value) ? value.expression : value
}

function classTokens(element) {
  const value = attribute(element, 'className')
  if (!value) return new Set()
  const parts =
    ts.isCallExpression(value) && ['cn', 'clsx', 'classNames'].includes(value.expression.getText())
      ? value.arguments
      : [value]
  return new Set(parts.filter(ts.isStringLiteralLike).flatMap((part) => part.text.split(/\s+/)))
}

function importedIcons(file) {
  const icons = new Set(['Icon', 'svg'])
  const namespaces = new Set()
  for (const statement of file.statements) {
    if (!ts.isImportDeclaration(statement) || statement.moduleSpecifier.text !== 'lucide-react')
      continue
    const imports = statement.importClause?.namedBindings
    if (imports && ts.isNamedImports(imports)) {
      for (const item of imports.elements) icons.add(item.name.text)
    }
    if (imports && ts.isNamespaceImport(imports)) namespaces.add(imports.name.text)
  }
  return (tag) => icons.has(tag) || /^[A-Z]\w*Icon$/.test(tag) || namespaces.has(tag.split('.')[0])
}

function visibleChildren(node) {
  return node.children.filter((child) => {
    if (ts.isJsxText(child)) return !!child.text.trim()
    if (ts.isJsxExpression(child)) {
      const value = child.expression
      return value && !(ts.isStringLiteralLike(value) && !value.text.trim())
    }
    if (ts.isJsxElement(child) && child.openingElement.tagName.getText() === 'span')
      return !classTokens(child.openingElement).has('sr-only')
    return true
  })
}

function selectionIndicator(element, child, icon) {
  if (!/(?:^|\.)Check(?:Icon)?$/.test(icon)) return false
  const pressed = attribute(element, 'aria-pressed')
  if (!pressed || !ts.isJsxExpression(child) || !child.expression) return false
  const value = child.expression
  if (ts.isConditionalExpression(value) && value.whenFalse.kind === ts.SyntaxKind.NullKeyword)
    return value.condition.getText() === pressed.getText()
  return (
    ts.isBinaryExpression(value) &&
    value.operatorToken.kind === ts.SyntaxKind.AmpersandAmpersandToken &&
    value.left.getText() === pressed.getText()
  )
}

function iconChildren(children, isIcon) {
  if (!children.length) return undefined
  const icons = children.map((node) => onlyIcon(node, isIcon))
  return icons.every(Boolean) ? icons.join('+') : undefined
}

function onlyIcon(node, isIcon) {
  if (ts.isJsxExpression(node) || ts.isParenthesizedExpression(node))
    return node.expression && onlyIcon(node.expression, isIcon)
  if (
    ts.isBinaryExpression(node) &&
    node.operatorToken.kind === ts.SyntaxKind.AmpersandAmpersandToken
  )
    return onlyIcon(node.right, isIcon)
  if (ts.isConditionalExpression(node)) {
    const yes = onlyIcon(node.whenTrue, isIcon)
    const no = onlyIcon(node.whenFalse, isIcon)
    if (node.whenTrue.kind === ts.SyntaxKind.NullKeyword) return no
    if (node.whenFalse.kind === ts.SyntaxKind.NullKeyword) return yes
    return yes && no && [yes, no].join('/')
  }
  if (ts.isJsxFragment(node) || ts.isJsxElement(node) || ts.isJsxSelfClosingElement(node)) {
    if (!ts.isJsxFragment(node)) {
      const tag = (ts.isJsxElement(node) ? node.openingElement : node).tagName.getText()
      if (isIcon(tag)) return tag
      if (tag !== 'span' || ts.isJsxSelfClosingElement(node)) return undefined
    }
    return iconChildren(visibleChildren(node), isIcon)
  }
}

export function findJsxDesignIssues(source, filePath, exceptions = []) {
  if (!filePath.endsWith('.tsx') || !/<(?:button|details)\b/.test(source)) return []
  const file = ts.createSourceFile(
    filePath,
    source,
    ts.ScriptTarget.Latest,
    true,
    ts.ScriptKind.TSX,
  )
  const isIcon = importedIcons(file)
  const allowed = new Set(exceptions.filter((e) => e.filePath === filePath).map((e) => e.digest))
  const issues = []
  const report = (node, rule, message, details = {}) => {
    issues.push({
      filePath,
      line: file.getLineAndCharacterOfPosition(node.getStart()).line + 1,
      rule,
      message,
      snippet: node.getText().replace(/\s+/g, ' ').slice(0, 160),
      ...details,
    })
  }

  function visit(node) {
    if (ts.isJsxElement(node) || ts.isJsxSelfClosingElement(node)) {
      const element = ts.isJsxElement(node) ? node.openingElement : node
      const tag = element.tagName.getText()
      const role = tag === 'button' && attribute(element, 'role')
      if (tag === 'button' && (!role || (ts.isStringLiteralLike(role) && role.text === 'button'))) {
        const children = ts.isJsxElement(node) ? visibleChildren(node) : []
        const prop = attribute(element, 'children')
        if (!children.length && prop) children.push(prop)
        const icon = iconChildren(children, isIcon)
        if (icon && !selectionIndicator(element, children[0], icon)) {
          const digest = createHash('sha256')
            .update(node.getText().replaceAll('\r\n', '\n'))
            .digest('hex')
            .slice(0, 20)
          if (!allowed.delete(digest))
            report(node, 'raw-icon-button', 'use IconButton with an action and target label', {
              icon,
              digest,
            })
        }
      }
      if (tag === 'details') {
        const tokens = classTokens(element)
        if (
          tokens.has('border') &&
          [...tokens].some((s) => /^rounded(?:-\w+)?$/.test(s)) &&
          [...tokens].some((s) => /^bg-muted(?:\/\d+)?$/.test(s)) &&
          !tokens.has('moldy-muted-panel')
        )
          report(element, 'muted-disclosure', 'use moldy-muted-panel for a muted disclosure')
      }
    }
    ts.forEachChild(node, visit)
  }
  visit(file)
  return issues
}
