import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import {
  Bold,
  Code,
  Ellipsis,
  FileCode,
  Italic,
  Link as LinkIcon,
  List,
  ListOrdered,
  Quote,
  Strikethrough,
} from 'lucide-react'
import { Markdown } from '@tiptap/markdown'
import type { ResolvedPos } from '@tiptap/pm/model'
import * as bold from '@tiptap/extension-bold'
import CodeBlock from '@tiptap/extension-code-block'
import * as italic from '@tiptap/extension-italic'
import { OrderedList } from '@tiptap/extension-list'
import Placeholder from '@tiptap/extension-placeholder'
import { EditorContent, markInputRule, markPasteRule, useEditor, useEditorState, type MarkdownParseHelpers, type MarkdownToken } from '@tiptap/react'
import { BubbleMenu } from '@tiptap/react/menus'
import StarterKit from '@tiptap/starter-kit'

import type { Field } from '../api/types'
import { Button, Select } from '../components/Control'
import { MarkdownSource } from './MarkdownSource'
import './MarkdownEditor.css'

const InstructionMarkdown = Markdown.extend({
  markdownTokenName: 'html',
  parseMarkdown(token: MarkdownToken, helpers: MarkdownParseHelpers) {
    // XML tags are prompt text, including names that HTML also uses.
    return token.block ? helpers.createNode('paragraph', undefined, [{ type: 'text', text: token.raw!.replace(/[\r\n]+$/, '') }]) : null
  },
})

// Tiptap also reads a letter or a roman numeral as the marker of a numbered list, which
// standard Markdown and the read view do not. It then draws "A. Smith wrote this." as a
// list, and loses a code block in a numbered item. This tokenizer matches nothing, so the
// standard parser reads each numbered list.
const StandardOrderedList = OrderedList.extend({
  markdownTokenizer: { name: 'orderedList', level: 'block', start: () => -1, tokenize: () => undefined },
})

const StandardBold = bold.Bold.extend({
  addInputRules() {
    return [
      markInputRule({ find: /(?:^|\s)(\*\*([^\s*](?:[^*]*[^\s*])?)\*\*)$/, type: this.type }),
      markInputRule({ find: bold.underscoreInputRegex, type: this.type }),
    ]
  },
  addPasteRules() {
    return [
      markPasteRule({ find: /(?:^|\s)(\*\*([^\s*](?:[^*]*[^\s*])?)\*\*)/g, type: this.type }),
      markPasteRule({ find: bold.underscorePasteRegex, type: this.type }),
    ]
  },
})

const StandardItalic = italic.Italic.extend({
  addInputRules() {
    return [
      markInputRule({ find: /(?:^|\s)(\*([^\s*](?:[^*]*[^\s*])?)\*)$/, type: this.type }),
      markInputRule({ find: italic.underscoreInputRegex, type: this.type }),
    ]
  },
  addPasteRules() {
    return [
      markPasteRule({ find: /(?:^|\s)(\*([^\s*](?:[^*]*[^\s*])?)\*)/g, type: this.type }),
      markPasteRule({ find: italic.underscorePasteRegex, type: this.type }),
    ]
  },
})

const FencedCodeBlock = CodeBlock.extend({
  renderMarkdown(node, helpers) {
    const text = helpers.renderChildren(node.content ?? [])
    const fence = '`'.repeat(Math.max(2, ...Array.from(text.matchAll(/`+/g), (match) => match[0].length)) + 1)
    return `${fence}${node.attrs?.language || ''}\n${text}\n${fence}`
  },
})

function MarkButton({
  pressed,
  label,
  onClick,
  children,
  disabled,
}: {
  pressed: boolean
  label: string
  onClick: () => void
  children: ReactNode
  disabled?: boolean
}) {
  return (
    <button
      type="button"
      aria-label={label}
      disabled={disabled}
      aria-pressed={pressed}
      className="dui-markdown-mark druks-button druks-button--quiet druks-button--compact druks-button--icon-only"
      onMouseDown={(event) => event.preventDefault()}
      onClick={onClick}
    >
      {children}
    </button>
  )
}

export function MarkdownEditor({
  field,
  id,
  value,
  onChange,
  onBlur,
  describedBy,
  isInvalid,
  toolbar = false,
  disabled = false,
}: {
  field: Pick<Extract<Field, { field: 'text_area' }>, 'name' | 'label' | 'placeholder' | 'rows' | 'isRequired'>
  id: string
  value: string
  onChange: (name: string, value: string) => void
  onBlur?: () => void
  describedBy?: string
  isInvalid: boolean
  toolbar?: boolean
  disabled?: boolean
}) {
  const [isSource, setIsSource] = useState(false)
  const sourceRef = useRef<MarkdownSource | null>(null)
  const onChangeRef = useRef(onChange)
  const onBlurRef = useRef(onBlur)
  const valueRef = useRef(value)
  // Tiptap puts the cursor at the end of the text that it loads, before a person is in the editor.
  const hasCursorRef = useRef(false)
  useEffect(() => {
    onChangeRef.current = onChange
    onBlurRef.current = onBlur
    if (!toolbar) valueRef.current = value
  })

  const editor = useEditor({
    ...(!toolbar ? { immediatelyRender: false } : {}),
    editable: !disabled,
    extensions: [
      StandardBold,
      StandardItalic,
      StarterKit.configure({
        bold: false,
        italic: false,
        underline: false,
        orderedList: false,
        ...(toolbar ? { trailingNode: false as const, codeBlock: false as const } : {}),
        heading: { levels: toolbar ? [1, 2, 3, 4, 5, 6] : [1, 2, 3] },
        link: {
          openOnClick: false,
          shouldAutoLink: (url) => ['http://', 'https://', 'ftp://', 'ftps://', 'mailto:'].some((scheme) => url.toLowerCase().startsWith(scheme)),
        },
      }),
      StandardOrderedList,
      ...(toolbar ? [FencedCodeBlock] : []),
      toolbar ? InstructionMarkdown : Markdown,
      Placeholder.configure({ placeholder: field.placeholder }),
    ],
    content: toolbar ? '' : value,
    contentType: 'markdown',
    editorProps: {
      attributes: {
        id,
        class: `dui-markdown-editor markdown-content ${toolbar ? 'druks-prose' : 'dui-markdown'}`,
        role: 'textbox',
        'aria-label': field.label,
        'aria-multiline': 'true',
        ...(describedBy ? { 'aria-describedby': describedBy } : {}),
        ...(isInvalid ? { 'aria-invalid': 'true' } : {}),
        ...(field.isRequired ? { 'aria-required': 'true' } : {}),
      },
      handleDOMEvents: {
        focus: () => {
          hasCursorRef.current = true
          return false
        },
        blur: () => {
          onBlurRef.current?.()
          return false
        },
      },
      handleTextInput: (view, from, to, text) => {
        const position = view.state.doc.resolve(from)
        if (sourceRef.current?.isLiteralParagraph(position.parent.toJSON()) || sourceRef.current?.isLiteralParagraph(position.parent.cut(position.parentOffset).toJSON())) {
          view.dispatch(view.state.tr.insertText(text, from, to))
          return true
        }
        return false
      },
      handleKeyDown: (view, event) => {
        if (event.key === 'Enter' && sourceRef.current?.isLiteralParagraph(view.state.selection.$from.parent.toJSON())) {
          view.dispatch(view.state.tr.insertText('\n').scrollIntoView())
          return true
        }
        return false
      },
      ...(toolbar ? { clipboardTextParser: (text: string, context: ResolvedPos) => sourceRef.current!.parsePaste(text, context) } : {}),
      handlePaste: (view, event, slice) => {
        const source = sourceRef.current
        const clipboard = event.clipboardData
        const text = clipboard?.getData('text/plain').replace(/\r\n?/g, '\n')
        const { $from, from, to } = view.state.selection
        if (!source || !text?.trim() || $from.parent.type.spec.code) return false
        if (source.isLiteralParagraph($from.parent.toJSON())) {
          // A blank line ends the section for Markdown, so only a new read of the source keeps the text as written.
          if (/\n[ \t]*\n/.test(text)) onChangeRef.current(field.name, source.insertLiteral(view.state, text))
          else view.dispatch(view.state.tr.insertText(text).scrollIntoView())
          return true
        }
        // Tiptap pastes all text from VS Code as a code block in the language of its file.
        const { mode } = JSON.parse(clipboard!.getData('vscode-editor-data') || '{}')
        const isProse = mode === 'markdown' || mode === 'plaintext'
        const isMarkdown = isProse || !clipboard!.getData('text/html')
        const pasted = isMarkdown ? source.parsePaste(text, $from) : slice
        if (!pasted.size) {
          onChangeRef.current(field.name, source.replaceRange(view.state.doc, from, to, text))
          return true
        }
        // ProseMirror opens each slice of plain text, which joins a pasted heading to the line before it.
        if (isProse || (isMarkdown && !pasted.openStart)) {
          view.dispatch(view.state.tr.replaceSelection(pasted).scrollIntoView())
          return true
        }
        return false
      },
    },
    onUpdate: ({ editor: current }) => {
      if (!toolbar) {
        const markdown = current.getMarkdown()
        if (markdown.trim() !== valueRef.current.trim()) onChangeRef.current(field.name, markdown)
      } else if (sourceRef.current) {
        const transaction = current.state.tr
        current.state.doc.descendants((node, position) => {
          if (node.type.name === 'paragraph' && sourceRef.current!.isLiteralParagraph(node.toJSON())) transaction.removeMark(position + 1, position + node.nodeSize - 1)
        })
        if (transaction.docChanged) {
          current.view.dispatch(transaction)
          return
        }
        const markdown = sourceRef.current.serialize(current.state.doc)
        if (markdown === valueRef.current) return
        valueRef.current = markdown
        onChangeRef.current(field.name, markdown)
      }
    },
  })

  useEffect(() => {
    if (toolbar && editor && (!sourceRef.current || value !== valueRef.current)) {
      hasCursorRef.current = editor.isFocused
      try {
        const source = new MarkdownSource(editor, value)
        sourceRef.current = source
        editor.commands.setContent(source.document.toJSON(), { emitUpdate: false })
      } catch (error) {
        if (!(error instanceof RangeError)) throw error
        sourceRef.current = null
        editor.commands.setContent('', { emitUpdate: false })
      }
      valueRef.current = value
    }
  }, [editor, value, toolbar])

  useEffect(() => {
    if (toolbar) editor?.setEditable(!disabled, false)
  }, [editor, disabled, toolbar])

  const marks = useEditorState({
    editor,
    selector: ({ editor: current }) => {
      if (!current) return null
      let literal = false
      current.state.doc.nodesBetween(current.state.selection.from, current.state.selection.to, (node) => {
        if (node.type.name === 'paragraph' && sourceRef.current?.isLiteralParagraph(node.toJSON())) literal = true
      })
      return {
        hasCursor: hasCursorRef.current,
        canFormat: !toolbar || !!sourceRef.current,
        literal,
        bold: current.isActive('bold'),
        italic: current.isActive('italic'),
        strike: current.isActive('strike'),
        code: current.isActive('code'),
        link: current.isActive('link'),
        bullet: current.isActive('bulletList'),
        ordered: current.isActive('orderedList'),
        quote: current.isActive('blockquote'),
        heading: current.getAttributes('heading').level ?? 'p',
        block: current.isActive('heading', { level: 1 })
          ? '1'
          : current.isActive('heading', { level: 2 })
            ? '2'
            : current.isActive('heading', { level: 3 })
              ? '3'
              : 'p',
      }
    },
  })

  const [more, setMore] = useState(false)
  const showSource = toolbar && (isSource || !marks?.canFormat)

  function toggleLink() {
    if (editor!.isActive('link')) {
      editor!.chain().focus().extendMarkRange('link').unsetLink().run()
      return
    }
    const href = window.prompt('Link URL', 'https://')
    if (href?.trim()) {
      const link = { href: href.trim() }
      if (editor!.state.selection.empty) {
        editor!.chain().focus().insertContent({ type: 'text', text: link.href, marks: [{ type: 'link', attrs: link }] }).run()
      } else {
        editor!.chain().focus().extendMarkRange('link').setLink(link).run()
      }
    }
  }

  return (
    <div
      className={toolbar ? 'dui-markdown-control' : 'dui-input dui-markdown-field'}
      style={{ '--dui-markdown-rows': field.rows } as CSSProperties}
    >
      {toolbar && editor && marks && (
        <div className="dui-markdown-bar" data-expanded={more || showSource || undefined}>
          <div className="dui-markdown-tools" data-more={more || undefined} role="toolbar" aria-label="Formatting">
            <select aria-label="Text style" value={marks.heading} disabled={disabled || showSource || marks.literal}
              onChange={event => {
                const level = event.target.value
                const chain = editor.chain().focus()
                if (level === 'p') chain.setParagraph().run()
                else chain.setHeading({ level: Number(level) as 1 | 2 | 3 | 4 | 5 | 6 }).run()
              }}>
              <option value="p">Text</option>
              <option value="1">Heading 1</option>
              <option value="2">Heading 2</option>
              <option value="3">Heading 3</option>
              <option value="4">Heading 4</option>
              <option value="5">Heading 5</option>
              <option value="6">Heading 6</option>
            </select>
            <MarkButton disabled={disabled || showSource || marks.literal} pressed={marks.hasCursor && marks.bold} label="Bold" onClick={() => editor.chain().focus().toggleBold().run()}><Bold size={16} aria-hidden /></MarkButton>
            <MarkButton disabled={disabled || showSource || marks.literal} pressed={marks.hasCursor && marks.italic} label="Italic" onClick={() => editor.chain().focus().toggleItalic().run()}><Italic size={16} aria-hidden /></MarkButton>
            <MarkButton disabled={disabled || showSource || marks.literal} pressed={marks.hasCursor && marks.strike} label="Strikethrough" onClick={() => editor.chain().focus().toggleStrike().run()}><Strikethrough size={16} aria-hidden /></MarkButton>
            <MarkButton disabled={disabled || showSource || marks.literal} pressed={marks.hasCursor && marks.code} label="Code" onClick={() => editor.chain().focus().toggleCode().run()}><Code size={16} aria-hidden /></MarkButton>
            <MarkButton disabled={disabled || showSource || marks.literal} pressed={marks.hasCursor && marks.link} label="Link" onClick={toggleLink}><LinkIcon size={16} aria-hidden /></MarkButton>
            <MarkButton disabled={disabled || showSource || marks.literal} pressed={marks.hasCursor && marks.bullet} label="List" onClick={() => editor.chain().focus().toggleBulletList().run()}><List size={16} aria-hidden /></MarkButton>
            <MarkButton disabled={disabled || showSource || marks.literal} pressed={marks.hasCursor && marks.ordered} label="Numbered list" onClick={() => editor.chain().focus().toggleOrderedList().run()}><ListOrdered size={16} aria-hidden /></MarkButton>
            <MarkButton disabled={disabled || showSource || marks.literal} pressed={marks.hasCursor && marks.quote} label="Quote" onClick={() => editor.chain().focus().toggleBlockquote().run()}><Quote size={16} aria-hidden /></MarkButton>
            <button type="button" className="dui-tools-more druks-button druks-button--quiet druks-button--icon-only" aria-label="More" aria-expanded={more} onClick={() => setMore(!more)}><Ellipsis aria-hidden /></button>
          </div>
          <Button variant="quiet" size="compact" aria-pressed={showSource} aria-describedby={!marks.canFormat ? `${id}-markdown-help` : undefined} disabled={disabled || !marks.canFormat} onClick={() => setIsSource(!showSource)}><FileCode size={16} aria-hidden="true" />Markdown</Button>
        </div>
      )}
      {!toolbar && !disabled && editor && marks ? (
        <BubbleMenu
          editor={editor}
          className="dui-markdown-bubble"
          options={{ placement: 'top', offset: 8 }}
          shouldShow={({ editor: current, from, to }) =>
            current.isEditable && from !== to && !current.isActive('codeBlock')
          }
        >
          <MarkButton
            pressed={marks.bold}
            label="Bold"
            onClick={() => editor.chain().focus().toggleBold().run()}
          >
            <Bold size={15} strokeWidth={1.8} />
          </MarkButton>
          <MarkButton
            pressed={marks.italic}
            label="Italic"
            onClick={() => editor.chain().focus().toggleItalic().run()}
          >
            <Italic size={15} strokeWidth={1.8} />
          </MarkButton>
          <MarkButton
            pressed={marks.strike}
            label="Strikethrough"
            onClick={() => editor.chain().focus().toggleStrike().run()}
          >
            <Strikethrough size={15} strokeWidth={1.8} />
          </MarkButton>
          <MarkButton
            pressed={marks.code}
            label="Code"
            onClick={() => editor.chain().focus().toggleCode().run()}
          >
            <Code size={15} strokeWidth={1.8} />
          </MarkButton>
          <MarkButton
            pressed={marks.link}
            label="Link"
            onClick={() => {
              if (editor.isActive('link')) {
                editor.chain().focus().unsetLink().run()
                return
              }
              const href = window.prompt('Link URL', editor.getAttributes('link').href ?? 'https://')
              if (href === null) return
              const next = href.trim()
              if (!next) {
                editor.chain().focus().unsetLink().run()
                return
              }
              editor.chain().focus().extendMarkRange('link').setLink({ href: next }).run()
            }}
          >
            <LinkIcon size={15} strokeWidth={1.8} />
          </MarkButton>
          <span className="dui-markdown-bubble-rule" />
          <Select
            aria-label="Text style"
            compact
            value={marks.block}
            onChange={(event) => {
              const next = event.target.value
              const chain = editor.chain().focus()
              if (next === 'p') chain.setParagraph().run()
              else chain.setHeading({ level: Number(next) as 1 | 2 | 3 }).run()
            }}
          >
            <option value="p">Text</option>
            <option value="1">Heading 1</option>
            <option value="2">Heading 2</option>
            <option value="3">Heading 3</option>
          </Select>
          <span className="dui-markdown-bubble-rule" />
          <MarkButton
            pressed={marks.bullet}
            label="Bullet list"
            onClick={() => editor.chain().focus().toggleBulletList().run()}
          >
            <List size={15} strokeWidth={1.8} />
          </MarkButton>
          <MarkButton
            pressed={marks.ordered}
            label="Numbered list"
            onClick={() => editor.chain().focus().toggleOrderedList().run()}
          >
            <ListOrdered size={15} strokeWidth={1.8} />
          </MarkButton>
          <MarkButton
            pressed={marks.quote}
            label="Quote"
            onClick={() => editor.chain().focus().toggleBlockquote().run()}
          >
            <Quote size={15} strokeWidth={1.8} />
          </MarkButton>
        </BubbleMenu>
      ) : null}
      {toolbar ? (
        <div hidden={showSource}>
          <div className="dui-input dui-markdown-field"><EditorContent editor={editor} /></div>
        </div>
      ) : <EditorContent editor={editor} />}
      {showSource && (
        <textarea
          className="dui-input dui-markdown-source"
          aria-label={`${field.label} in Markdown`}
          aria-describedby={[describedBy, !marks?.canFormat ? `${id}-markdown-help` : undefined].filter(Boolean).join(' ') || undefined}
          aria-invalid={isInvalid || undefined}
          required={field.isRequired}
          placeholder={field.placeholder}
          rows={field.rows}
          value={value}
          disabled={disabled}
          onChange={(event) => { setIsSource(true); onChangeRef.current(field.name, event.target.value) }}
          onBlur={onBlur}
        />
      )}
      {toolbar && marks && !marks.canFormat && <span className="druks-field-help" id={`${id}-markdown-help`}>This text has parts that the formatted view cannot show. Edit it as Markdown.</span>}
    </div>
  )
}
