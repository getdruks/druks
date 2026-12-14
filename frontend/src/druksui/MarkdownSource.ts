import type { Editor, JSONContent } from '@tiptap/core'
import { Slice, type Node, type ResolvedPos } from '@tiptap/pm/model'
import type { EditorState } from '@tiptap/pm/state'

/**
 * Serializes edits while keeping the original source of unchanged blocks and undone edits.
 * Throws RangeError when tokens omit source, content is hidden, or the document is invalid.
 */
export class MarkdownSource {
  private readonly editor: Editor
  private readonly source: string
  private readonly blocks: { start: number; end: number; nodes: Node[] }[] = []
  readonly document: Node

  constructor(editor: Editor, source: string) {
    this.editor = editor
    this.source = source
    const manager = editor.storage.markdown.manager
    // Tiptap exposes no encoder option; its private encoder escapes text sent directly to the model.
    Object.defineProperty(manager, 'encodeTextForMarkdown', {
      configurable: true,
      value: this.encodeText.bind(this),
    })
    const tokens = manager.instance.lexer(source)
    const covered = tokens.map((token) => token.raw).join('')
    const normalized = source.replace(/\r\n?/g, '\n')
    // Marked records one trailing list space or tab as a newline.
    if (covered !== normalized && covered !== normalized.replace(/[ \t]$/, '\n')) {
      throw new RangeError('Markdown tokens do not cover the source')
    }
    manager.instance.walkTokens(tokens, (token) => {
      if (token.type === 'table' || token.type === 'image' || (token.type === 'list_item' && token.task) || (token.type === 'html' && !token.block && !this.keepsLiteralText(token.raw.trimEnd()))) {
        throw new RangeError('Markdown contains content the formatted editor cannot show faithfully')
      }
    })
    // Each block needs the document's definitions to resolve reference links in isolation.
    const definitions = tokens.filter((token) => token.type === 'def').map((token) => token.raw).join('\n')
    let offset = 0
    for (const token of tokens) {
      const start = offset
      for (let index = 0; index < token.raw.length; index += 1) {
        offset += source.slice(offset, offset + 2) === '\r\n' ? 2 : 1
      }
      if (token.type === 'space') continue
      const raw = source.slice(start, offset).replace(/[\r\n]+$/, '')
      const parsed = token.type === 'def' ? [] : manager.parse(raw + (definitions ? `\n\n${definitions}` : '')).content ?? []
      if (definitions) {
        while (parsed.at(-1)?.type === 'paragraph' && !parsed.at(-1)?.content?.length) parsed.pop()
      }
      const nodes = parsed.map((node) => editor.schema.nodeFromJSON(node))
      this.blocks.push({ start, end: start + raw.length, nodes })
    }
    const nodes = this.blocks.flatMap((block) => block.nodes)
    this.document = nodes.length ? editor.schema.topNodeType.create(null, nodes) : editor.schema.topNodeType.createAndFill()!
    this.document.check()
  }

  serialize(document: Node): string {
    if (document.eq(this.document)) return this.source
    const nodes: Node[] = []
    document.forEach((node) => nodes.push(node))
    let firstBlock = 0
    let firstNode = 0
    while (firstBlock < this.blocks.length) {
      const block = this.blocks[firstBlock]!
      if (!block.nodes.every((node, index) => nodes[firstNode + index]?.eq(node))) break
      firstNode += block.nodes.length
      firstBlock += 1
    }
    let lastBlock = this.blocks.length
    let lastNode = nodes.length
    while (lastBlock > firstBlock) {
      const block = this.blocks[lastBlock - 1]!
      if (lastNode - block.nodes.length < firstNode || !block.nodes.every((node, index) => nodes[lastNode - block.nodes.length + index]?.eq(node))) break
      lastNode -= block.nodes.length
      lastBlock -= 1
    }
    const fits = (block: { nodes: Node[] }, index: number) =>
      index + block.nodes.length <= lastNode && block.nodes.every((node, offset) => nodes[index + offset]!.eq(node))
    // kept[block][node] counts the blocks from that block on that keep their source in the nodes from that node on.
    const kept = Array.from({ length: lastBlock - firstBlock + 1 }, () => new Array<number>(lastNode - firstNode + 1).fill(0))
    for (let blockIndex = lastBlock - 1; blockIndex >= firstBlock; blockIndex -= 1) {
      const block = this.blocks[blockIndex]!
      const row = kept[blockIndex - firstBlock]!
      const next = kept[blockIndex - firstBlock + 1]!
      for (let nodeIndex = lastNode; nodeIndex >= firstNode; nodeIndex -= 1) {
        const column = nodeIndex - firstNode
        const withBlock = block.nodes.length && fits(block, nodeIndex) ? 1 + next[column + block.nodes.length]! : 0
        row[column] = Math.max(withBlock, next[column]!, row[column + 1] ?? 0)
      }
    }
    const keptAt = new Map<number, number>()
    let keptNode = firstNode
    for (let blockIndex = firstBlock; blockIndex < lastBlock; blockIndex += 1) {
      const block = this.blocks[blockIndex]!
      if (!block.nodes.length) continue
      const row = kept[blockIndex - firstBlock]!
      const next = kept[blockIndex - firstBlock + 1]!
      const keepsBlock = () => fits(block, keptNode) && row[keptNode - firstNode] === 1 + next[keptNode - firstNode + block.nodes.length]!
      while (!keepsBlock() && keptNode < lastNode && row[keptNode - firstNode] === row[keptNode - firstNode + 1]) keptNode += 1
      if (keepsBlock()) {
        keptAt.set(blockIndex, keptNode)
        keptNode += block.nodes.length
      }
    }
    const changes: { start: number; end: number; text: string }[] = []
    let changedBlock = firstBlock
    let changedNode = firstNode
    for (let blockIndex = firstBlock; blockIndex <= lastBlock; blockIndex += 1) {
      const block = this.blocks[blockIndex]
      let nodeIndex = lastNode
      if (blockIndex < lastBlock) {
        const nextKept = [...keptAt].find(([index]) => index > blockIndex)?.[1] ?? lastNode
        nodeIndex = block!.nodes.length
          ? keptAt.get(blockIndex) ?? -1
          : Math.min(nextKept, changedNode + this.blocks.slice(changedBlock, blockIndex).reduce((count, item) => count + item.nodes.length, 0))
      }
      if (nodeIndex < 0) continue
      if (changedBlock < blockIndex || changedNode < nodeIndex) {
        const start = this.blocks[changedBlock]?.start ?? this.source.length
        const end = blockIndex > changedBlock ? this.blocks[blockIndex - 1]!.end : start
        const content = nodes.slice(changedNode, nodeIndex).map((node) => this.trimMarkSpaces(node.toJSON())).flatMap((node) => this.removeEmptyListItems(node))
        let text = this.editor.storage.markdown.manager.serialize({ type: 'doc', content })
        const before = this.source.slice(0, start)
        const after = this.source.slice(end)
        if (text && before && !/(?:\r?\n){2}$/.test(before)) text = (before.endsWith('\n') ? '\n' : '\n\n') + text
        if (text && after.trim() && !/^(?:\r?\n){2}/.test(after)) text += after.startsWith('\n') ? '\n' : '\n\n'
        changes.push({ start, end, text })
      }
      changedBlock = blockIndex + 1
      changedNode = nodeIndex + (block?.nodes.length ?? 0)
    }
    let markdown = this.source
    for (const change of changes.reverse()) {
      markdown = markdown.slice(0, change.start) + change.text + markdown.slice(change.end)
    }
    return markdown
  }

  /** Reads pasted text as Markdown. The slice is empty when the formatted editor cannot show the text. */
  parsePaste(text: string, context: ResolvedPos): Slice {
    try {
      const { content } = new MarkdownSource(this.editor, text).document
      const followsText = context.depth === 1 && context.parentOffset > 0
      return followsText && content.firstChild!.type.name !== 'paragraph' ? new Slice(content, 0, 0) : Slice.maxOpen(content)
    } catch (error) {
      if (!(error instanceof RangeError)) throw error
      return Slice.empty
    }
  }

  /** Serializes the document with Markdown text as blocks of its own in place of a range. */
  replaceRange(document: Node, from: number, to: number, text: string): string {
    const before = this.serialize(document.cut(0, from)).trimEnd()
    const after = this.serialize(document.cut(to)).replace(/^\s*\n/, '')
    return [before, text, after].filter((part) => part.trim()).join('\n\n')
  }

  /** Serializes the document with text in place of the selection, as written. */
  insertLiteral(state: EditorState, text: string): string {
    const placeholder = '\uE000'
    return this.serialize(state.tr.insertText(placeholder).doc).replace(placeholder, () => text)
  }

  isLiteralParagraph(node: JSONContent): boolean {
    if (node.type !== 'paragraph') return false
    const text = node.content?.map((child) => child.text ?? '\n').join('') ?? ''
    // An unclosed HTML block must not absorb the paragraph after it on reopen.
    const token = this.editor.storage.markdown.manager.instance.lexer(`${text}\n\nFollowing paragraph.`)[0]
    return token?.type === 'html' && !!token.block && token.raw.replace(/\n+$/, '') === text
  }

  private trimMarkSpaces(node: JSONContent): JSONContent {
    if (!node.content) return node
    return { ...node, content: node.content.flatMap((child) => {
      if (child.type !== 'text' || !child.marks?.length || child.marks.some((mark) => mark.type === 'code')) return [this.trimMarkSpaces(child)]
      const text = child.text!
      const leading = text.match(/^\s+/)?.[0] ?? ''
      const trailing = text.slice(leading.length).match(/\s+$/)?.[0] ?? ''
      return [
        ...(leading ? [{ type: 'text', text: leading }] : []),
        ...(text.trim() ? [{ ...child, text: text.trim() }] : []),
        ...(trailing ? [{ type: 'text', text: trailing }] : []),
      ]
    }) }
  }

  private removeEmptyListItems(node: JSONContent): JSONContent[] {
    if (!node.content) return [node]
    const content = node.content.flatMap((child) => this.removeEmptyListItems(child))
    if (node.type === 'listItem' && content.every((child) => child.type === 'paragraph' && !child.content?.length)) return []
    if ((node.type === 'bulletList' || node.type === 'orderedList') && !content.length) return []
    return [{ ...node, content }]
  }

  private keepsLiteralText(source: string, text = source, node?: JSONContent): boolean {
    // Surrounding words test inline syntax without interpreting it as a block marker.
    for (const mark of node?.marks ?? []) {
      const delimiter = { bold: '**', italic: '*', strike: '~~' }[mark.type]
      if (delimiter) source = `${delimiter}${source}${delimiter}`
      if (mark.type === 'link') source = `[${source}](https://example.com)`
    }
    const probe = this.editor.schema.nodeFromJSON(this.editor.storage.markdown.manager.parse(`before ${source} after`))
    return probe.textContent === `before ${text} after`
  }

  private encodeText(text: string, node: JSONContent, parent?: JSONContent, keepsTags = true): string {
    if ((parent && this.isLiteralParagraph(parent)) || parent?.type === 'codeBlock' || node.marks?.some((mark) => mark.type === 'code')) return text
    const manager = this.editor.storage.markdown.manager
    const tokens = manager.instance.Lexer.lexInline(text, manager.instance.defaults)
    const index = parent?.content?.indexOf(node) ?? -1
    const laterText = parent?.content?.slice(index + 1).filter((child) => JSON.stringify(child.marks) === JSON.stringify(node.marks)).map((child) => child.text).join('').toLowerCase() ?? ''
    let encoded = ''
    for (let tokenIndex = 0; tokenIndex < tokens.length; tokenIndex += 1) {
      const token = tokens[tokenIndex]!
      const tag = token.type === 'html' && token.raw.match(/^<([a-z][\w-]*)(?:\s[^>]*)?>$/i)
      const closingTag = tag && `</${tag[1]!.toLowerCase()}>`
      const closing = closingTag ? tokens.findIndex((next, position) => position > tokenIndex && next.type === 'html' && next.raw.toLowerCase() === closingTag) : -1
      if (closing > tokenIndex && keepsTags) {
        const literal = tokens.slice(tokenIndex, closing + 1).map((part) => part.raw).join('')
        if (this.keepsLiteralText(literal)) {
          encoded += literal
          tokenIndex = closing
          continue
        }
      }
      // Tiptap shows an opening tag, the next closing tag of its name under the same marks,
      // and all text between them as written.
      const hasClosingTag = closing > tokenIndex || (closingTag && laterText.includes(closingTag))
      let literal = token.raw
        .replace(/\\(?=[!"#$%&'()*+,\-./:;<=>?@[\]\\^_`{|}~])/g, '\\\\')
        .replace(/&(?=(?:#\d+|#x[\da-f]+|[a-z][a-z\d]+);)/gi, '\\&')
        .replace(/<(?=[!?])|<\/?[a-z][^>]*>/gi, (tag) => tag !== '<' && keepsTags && !hasClosingTag && this.keepsLiteralText(tag) ? tag : `\\${tag}`)
      for (let index = 0; index < literal.length && !this.keepsLiteralText(literal, token.raw, node); index += 1) {
        if ('*_~`[]'.includes(literal[index]!)) {
          literal = literal.slice(0, index) + '\\' + literal.slice(index)
          index += 1
        }
      }
      encoded += literal
    }
    for (const [mark, delimiter] of [['bold', '*'], ['italic', '*'], ['strike', '~'], ['code', '`']] as const) {
      if (encoded.startsWith(delimiter) && parent?.content?.[index - 1]?.marks?.some((item) => item.type === mark)) encoded = `\\${encoded}`
      if (encoded.endsWith(delimiter) && parent?.content?.[index + 1]?.marks?.some((item) => item.type === mark)) {
        const backslashes = encoded.slice(0, -1).match(/\\+$/)?.[0].length ?? 0
        if (backslashes % 2 === 0) encoded = `${encoded.slice(0, -1)}\\${delimiter}`
      }
    }
    const trailingBackslashes = encoded.match(/\\+$/)?.[0].length ?? 0
    if (trailingBackslashes % 2 && (node.marks?.length || parent?.content?.[index + 1]?.marks?.length)) encoded += '\\'
    if (index === 0 && parent?.type === 'paragraph') {
      encoded = encoded.replace(/^[ \t]+/, '').replace(/^\[(?=[^\]\n]+\]:)/, '\\[')
    }
    if (index === 0 || parent?.content?.[index - 1]?.type === 'hardBreak') {
      encoded = encoded.replace(/^( {0,3}\d*)([-+*.)](?=\s|$)|#(?=#|\s|$)|>|[-=](?=[-=]*\s*$)|\*(?=[* ]{2,}$)|_(?=[_ ]{2,}$)|[`~](?=[`~]{2}))/, '$1\\$2')
    }
    encoded = encoded.replace(/\n( {0,3}\d*)([-+*.)](?=\s|$)|#(?=#|\s|$)|>|[-=](?=[-=]*\s*$)|\*(?=[* ]{2,}$)|_(?=[_ ]{2,}$)|[`~](?=[`~]{2}))/g, '\n$1\\$2')
    // At a line start a tag can begin an HTML block, but the probes above test each tag inside a line.
    if (keepsTags && text.includes('\n') && !this.keepsLiteralText(`\n${encoded}`, `\n${text}`)) return this.encodeText(text, node, parent, false)
    return encoded
  }
}
