import { useEffect } from 'react'
import { Slice, type Node as DocumentNode } from '@tiptap/pm/model'
import { EditorContent, Node, useEditor, type JSONContent } from '@tiptap/react'
import StarterKit from '@tiptap/starter-kit'

import { RUN_VALUES, VALUE_TEMPLATE } from '../lib/workflowFile'
import { workflowLabel } from '../lib/workflows'

const Value = Node.create({
  name: 'workflowValue',
  group: 'inline',
  inline: true,
  atom: true,
  addAttributes: () => ({ name: {}, source: {}, missing: {} }),
  renderHTML({ node }) {
    const label = workflowLabel(node.attrs.name)
    return ['span', {
      class: node.attrs.missing ? 'wf-chip wf-chip--bad' : 'wf-chip',
      role: 'img', 'aria-label': label,
    }, label]
  },
  renderText: ({ node }) => node.attrs.source,
})

const plainText = StarterKit.configure({
  blockquote: false, bold: false, bulletList: false, code: false, codeBlock: false, hardBreak: false,
  heading: false, horizontalRule: false, italic: false, link: false, listItem: false, listKeymap: false,
  orderedList: false, strike: false, trailingNode: false, underline: false,
})

function chip(match: RegExpMatchArray, names: string[]) {
  const name = match[1]!
  const missing = !names.includes(name) && !RUN_VALUES.includes(name)
  return { name, source: match[0], missing }
}

function promptDocument(text: string, names: string[]): JSONContent {
  const paragraphs = text.split('\n').map((line) => {
    const content: JSONContent[] = []
    let offset = 0
    for (const match of line.matchAll(VALUE_TEMPLATE)) {
      if (match.index > offset) content.push({ type: 'text', text: line.slice(offset, match.index) })
      content.push({ type: Value.name, attrs: chip(match, names) })
      offset = match.index + match[0].length
    }
    if (offset < line.length) content.push({ type: 'text', text: line.slice(offset) })
    return { type: 'paragraph', content }
  })
  return { type: 'doc', content: paragraphs }
}

function promptText(document: DocumentNode) {
  const lines: string[] = []
  document.forEach((paragraph) => lines.push(paragraph.textBetween(0, paragraph.content.size, '', (node) => node.attrs.source)))
  return lines.join('\n')
}

export function WorkflowPrompt({ value, names, error, onChange }: {
  value: string
  names: string[]
  error: string | null
  onChange: (value: string) => void
}) {
  const editor = useEditor({
    extensions: [plainText, Value],
    content: promptDocument(value, names),
    editorProps: {
      attributes: {
        role: 'textbox', class: 'wf-prompt', 'aria-label': 'Instructions', 'aria-multiline': 'true',
        ...(error ? { 'aria-invalid': 'true', 'aria-describedby': 'wf-prompt-error' } : {}),
      },
      handlePaste(view, event) {
        const text = event.clipboardData?.getData('text/plain')
        if (!text) return false
        const document = view.state.schema.nodeFromJSON(promptDocument(text.replace(/\r\n?/g, '\n'), names))
        view.dispatch(view.state.tr.replaceSelection(Slice.maxOpen(document.content)))
        return true
      },
    },
    onUpdate({ editor }) {
      onChange(promptText(editor.state.doc))
    },
  })

  useEffect(() => {
    if (!editor) return
    const { state } = editor
    const desired = state.schema.nodeFromJSON(promptDocument(value, names))
    if (state.doc.eq(desired)) return
    if (promptText(state.doc) !== value) {
      editor.commands.setContent(desired, { emitUpdate: false })
      return
    }
    const transaction = state.tr
    state.doc.descendants((node, position) => {
      if (!node.isText) return
      for (const match of node.text!.matchAll(VALUE_TEMPLATE)) {
        const from = transaction.mapping.map(position + match.index)
        transaction.replaceWith(from, from + match[0].length, state.schema.node(Value.name, chip(match, names)))
      }
    })
    if (transaction.docChanged) editor.view.dispatch(transaction)
    else editor.commands.setContent(desired, { emitUpdate: false })
  }, [editor, value, names])

  return <div>
    <span className="druks-control-label">Instructions</span>
    <EditorContent editor={editor} />
    {error && <p className="wf-error" id="wf-prompt-error">{error}</p>}
    {names.length > 0 && <div className="wf-insert">Insert
      {names.map((name) => <button key={name} type="button" className="wf-chip"
        onMouseDown={(event) => event.preventDefault()}
        onClick={() => {
          if (!editor) return
          const append = !editor.isFocused
          const insert = editor.chain().focus(append ? 'end' : null)
          if (append && value && !/\s$/.test(value)) insert.insertContent(' ')
          insert.insertContent({
            type: Value.name, attrs: { name, source: `{{ workflow.${name} }}`, missing: false },
          }).run()
        }}>{workflowLabel(name)}</button>)}
    </div>}
  </div>
}
