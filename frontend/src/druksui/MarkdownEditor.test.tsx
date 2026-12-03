import { useState } from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { TiptapEditorHTMLElement } from '@tiptap/core'
import { afterEach, expect, it, vi } from 'vitest'

import { MarkdownEditor } from './MarkdownEditor'

afterEach(() => { cleanup(); vi.restoreAllMocks() })

it.each([
  ['Heading', '## Review'],
  ['Bold', '**Review**'],
  ['List', '- Review'],
  ['Code', '`Review`'],
  ['Link', '[Review](https://example.com)'],
])('applies %s from the toolbar and emits markdown', async (label, markdown) => {
  vi.spyOn(window, 'prompt').mockReturnValue('https://example.com')
  const onChange = vi.fn()
  render(<MarkdownEditor
    field={{ name: 'instructions', label: 'Instructions', placeholder: '', rows: 8, isRequired: false }}
    id="instructions"
    value="Review"
    onChange={onChange}
    isInvalid={false}
    toolbar
  />)
  const textbox = screen.getByRole('textbox', { name: 'Instructions' }) as TiptapEditorHTMLElement
  act(() => { textbox.editor!.commands.selectAll() })
  fireEvent.click(within(screen.getByRole('toolbar', { name: 'Formatting' })).getByRole('button', { name: label }))
  await waitFor(() => expect(onChange).toHaveBeenLastCalledWith('instructions', markdown))
  expect(within(screen.getByRole('toolbar', { name: 'Formatting' })).getByRole('button', { name: label }).getAttribute('aria-pressed')).toBe('true')
})

const cases: Record<string, string> = {
  nested: '- a\n  - b\n    - c\n- d\n',
  ordered5: '5. five\n6. six\n',
  table: '| a | b |\n|---|---|\n| 1 | 2 |\n',
  fencedLang: '```python\nprint("`x`")\n```\n',
  fenceInFence: '````md\n```\ninner\n```\n````\n',
  inlineHtml: 'Press <kbd>Ctrl</kbd> and <br> go.\n',
  jinja: 'Hello {{ user.name }}\n{% if x %}yes{% endif %}\n',
  xmlSections: '<role>\nYou are X.\n</role>\n\n<rules>\n- a\n</rules>\n',
  xmlInline: 'Answer inside <answer></answer> tags & keep Q&A short.\n',
  hardBreakSpaces: 'line one  \nline two\n',
  hardBreakBackslash: 'line one\\\nline two\n',
  trailingSpaces: 'text   \n',
  blankLines: 'a\n\n\n\nb\n',
  starBullets: '* a\n* b\n',
  underscoreEm: '_em_ and __strong__\n',
  escapes: '\\*not em\\* and 2 \\< 3 and snake_case_word and C:\\path\n',
  linkTitle: '[x](https://e.com "Title")\n',
  headingTrailing: '## Heading ##\n',
  frontMatter: '---\ntitle: x\n---\n\nBody\n',
  crlf: 'a\r\nb\r\n\r\n- c\r\n',
  setext: 'Title\n=====\n\nBody\n',
  refLink: '[Guide][g]\n\n[g]: https://example.com\n',
  image: '![alt](https://e.com/a.png)\n',
  tasks: '- [ ] todo\n- [x] done\n',
  strike: '~~old~~ new\n',
  autolink: 'See <https://x.com> and https://y.com\n',
  comment: 'Keep this.\n<!-- note to self -->\nAnd this.\n',
  h4: '#### Deep heading\n',
  blockquote: '> quote\n> more\n',
  plainLines: 'Line one\nLine two\n',
  numberedText: 'Step 1. Do it\n1) not a list?\n',
  hr: 'a\n\n***\n\nb\n',
  indentedCode: '    code line\n',
  security: '# Security engineer\n\nYou are the team\'s security engineer.\n\n## How you work\n- Read the whole diff.\n- Name the file.\n',
}

const instructionPrompts: Record<string, string> = {
  ticketSample: "You are the team's security engineer.\n\n## How you work\n- Read the whole diff before you comment.\n- Name the file and the line for every finding.\n\n## When you are not sure\nSay what you checked.",
  boldCodeLinks: 'Use **short** answers. Run `npm test` before you reply. See [the guide](https://example.com/guide).\n\n```bash\nnpm test\n```',
  numbered: '1. Read the ticket.\n2. Write a plan.\n   - Keep it short.\n3. Ask before you merge.',
  jinja: 'Hello {{ user.name }}.\n\n{% if ticket %}Work on {{ ticket.id }}.{% endif %}',
  quote: '> Be kind.\n\nThen answer.',
  xmlParagraphs: '<role>\nYou review pull requests.\n</role>\n\n<tone>\nPlain and short.\n</tone>',
  xmlWithList: '<rules>\n- Never merge.\n- Ask first.\n</rules>',
  xmlWithListBlankLines: '<rules>\n\n- Never merge.\n- Ask first.\n\n</rules>',
  xmlWithHeading: '<instructions>\n## Steps\nRead the diff.\n</instructions>',
  xmlInlineMention: 'Think inside <thinking> tags, then answer inside <answer></answer> tags.',
  xmlExample: '<example>\nUser: Where is my order?\nAssistant: It ships today.\n</example>',
  xmlNumbered: '<steps>\n1. Read.\n2. Reply.\n</steps>',
  xmlBold: '<context>\nThe user is **always** a developer.\n</context>',
  xmlCode: '<format>\nReply as `JSON`.\n</format>',
  standardTagOutput: '<output>\nReturn JSON only.\n</output>',
  standardTagInput: '<input>\n{{ ticket.body }}\n</input>',
  standardTagCode: '<code>\nprint(1)\n</code>',
  standardTagSummary: '<summary>\nOne line.\n</summary>',
  standardTagData: '<data>\n{{ rows }}\n</data>',
  standardTagSource: '<source>\nThe wiki.\n</source>',
  standardTagSection: '<section>\nNotes.\n</section>',
  inlineStandardMention: 'Never use <b> or <i> in replies.',
  br: 'Line one<br>line two',
  comment: 'Keep this short.\n\n<!-- TODO: add examples -->',
  table: '| Severity | Action |\n|---|---|\n| high | fix now |',
  taskList: '- [ ] Run the tests\n- [x] Read the diff',
  image: 'See ![diagram](https://example.com/a.png).',
  emoji: 'Ship it 🚀 when **all** checks pass ✅.',
  html_entity: 'Use &nbsp; and &copy; as needed.',
  referenceLinks: 'See [the guide][g].\n\n[g]: https://example.com/guide',
  frontMatter: '---\nname: reviewer\n---\n\nReview code.',
  escapedChars: 'Use \\*literal stars\\* and \\_underscores\\_.',
  claudeStyle: 'You are a helpful assistant.\n\n<instructions>\nAnswer the question in the <question> tags.\n</instructions>\n\n<question>\n{{ question }}\n</question>',
}

function renderEditor(value: string) {
  const onChange = vi.fn()
  function Instructions() {
    const [instructions, setInstructions] = useState(value)
    return <MarkdownEditor
      field={{ name: 'instructions', label: 'Instructions', placeholder: '', rows: 8, isRequired: false }}
      id="instructions"
      value={instructions}
      onChange={(name, next) => { onChange(name, next); setInstructions(next) }}
      isInvalid={false}
      toolbar
    />
  }
  const view = render(<Instructions />)
  const editor = (view.container.querySelector('.tiptap') as TiptapEditorHTMLElement).editor!
  return { ...view, onChange, editor }
}

it.each(Object.entries(cases))('keeps untouched %s source after editing another block', (name, source) => {
  const value = `Edit here.\n\n${source}`
  const { editor, onChange } = renderEditor(value)
  if (['table', 'inlineHtml', 'image', 'tasks'].includes(name)) {
    const sourceInput = screen.getByRole('textbox', { name: 'Instructions in Markdown' })
    expect(sourceInput).toHaveProperty('value', value.replace(/\r\n/g, '\n'))
    expect(screen.getByRole('button', { name: 'Markdown' })).toHaveProperty('disabled', true)
    expect(onChange).not.toHaveBeenCalled()
    fireEvent.change(sourceInput, { target: { value: `X${value}` } })
    expect(onChange).toHaveBeenLastCalledWith('instructions', `X${value}`)
    fireEvent.change(sourceInput, { target: { value } })
    expect(onChange).toHaveBeenLastCalledWith('instructions', value)
  } else {
    expect(screen.getByRole('textbox', { name: 'Instructions' })).toBeTruthy()
    expect(() => editor.state.doc.check()).not.toThrow()
    act(() => { editor.commands.focus('end', { scrollIntoView: false }) })
    act(() => { editor.commands.setTextSelection(1) })
    act(() => { editor.commands.blur() })
    fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
    expect(screen.getByRole('textbox', { name: 'Instructions in Markdown' })).toHaveProperty('value', value.replace(/\r\n/g, '\n'))
    fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
    expect(onChange).not.toHaveBeenCalled()
    act(() => { editor.view.dispatch(editor.state.tr.insertText('X', 1)) })
    expect(onChange).toHaveBeenLastCalledWith('instructions', `X${value}`)
    act(() => { editor.view.dispatch(editor.state.tr.delete(1, 2)) })
    expect(onChange).toHaveBeenLastCalledWith('instructions', value)
  }
})

it.each([
  'Wrap the answer in <answer> tags. Use GITHUB_TOKEN & R&D. Path C:\\tmp. 1 < 2 > 0.',
  '*.py',
  '~/reports',
  '[optional]',
  '2 * 3',
  '_',
])('reopens typed text unchanged: %s', (text) => {
  const { editor, onChange, unmount } = renderEditor('')
  act(() => { editor.commands.insertContent({ type: 'text', text }) })
  const source = onChange.mock.lastCall![1] as string
  expect(source).toBe(text)
  unmount()
  const reopened = renderEditor(source).editor.state.doc
  expect(reopened.childCount).toBe(1)
  expect(reopened.firstChild?.type.name).toBe('paragraph')
  expect(reopened.textContent).toBe(text)
})

it.each([
  ['repeated reference definitions', 'Use the [guide][docs] first.\n\n[docs]: https://example.com/a\n\nCheck the [guide][docs] again.\n\n[docs]: https://example.com/a\n\n## Rules\n\n- Keep every word.\n\nLast line.\n'],
  ['table', 'Intro.\n\n| Severity | Meaning |\n|---|---|\n| high | fix now |\n\nOutro.'],
  ['inline image', 'See ![diagram](u) here.'],
  ['nested image', '> See ![diagram](u) here.'],
  ['inline HTML', 'Press <kbd>Ctrl</kbd>.'],
])('opens %s in source view and replaces all its content without hidden leftovers', (_name, value) => {
  const { onChange } = renderEditor(value)
  const source = screen.getByRole('textbox', { name: 'Instructions in Markdown' })
  expect(source).toHaveProperty('value', value)
  expect(screen.queryByRole('textbox', { name: 'Instructions' })).toBeNull()
  expect(screen.getByRole('button', { name: 'Markdown' })).toHaveProperty('disabled', true)
  const reason = screen.getByText('This text has parts that the formatted view cannot show. Edit it as Markdown.')
  expect(reason.classList.contains('druks-field-help')).toBe(true)
  expect(screen.getByRole('button', { name: 'Markdown' }).getAttribute('aria-describedby')).toBe(reason.id)
  expect(onChange).not.toHaveBeenCalled()
  fireEvent.change(source, { target: { value: 'Brand new instructions.' } })
  expect(onChange).toHaveBeenLastCalledWith('instructions', 'Brand new instructions.')
  fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
  expect(screen.getByRole('textbox', { name: 'Instructions' }).textContent).toBe('Brand new instructions.')
  expect(screen.queryByText(reason.textContent!)).toBeNull()
})

it.each(Object.entries(instructionPrompts))('opens the %s prompt in its expected view and keeps its source', (name, value) => {
  const { editor, onChange } = renderEditor(value)
  const sourceOnly = ['inlineStandardMention', 'br', 'table', 'taskList', 'image'].includes(name)
  expect(!!screen.queryByRole('textbox', { name: 'Instructions in Markdown' })).toBe(sourceOnly)
  expect(onChange).not.toHaveBeenCalled()
  if (sourceOnly) {
    expect(screen.getByRole('textbox', { name: 'Instructions in Markdown' })).toHaveProperty('value', value)
  } else {
    fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
    expect(screen.getByRole('textbox', { name: 'Instructions in Markdown' })).toHaveProperty('value', value)
    fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
    act(() => { editor.commands.insertContentAt(0, { type: 'paragraph', content: [{ type: 'text', text: 'New instruction.' }] }) })
    expect(onChange).toHaveBeenLastCalledWith('instructions', `New instruction.\n\n${value}`)
  }
})

it.each([' ', '\t'])('keeps a list with trailing %j in formatted view', (space) => {
  const value = `- one\n- two${space}`
  const { editor, onChange } = renderEditor(value)
  expect(screen.getAllByRole('listitem')).toHaveLength(2)
  act(() => { editor.view.dispatch(editor.state.tr.insertText('X', 3)) })
  act(() => { editor.view.dispatch(editor.state.tr.delete(3, 4)) })
  expect(onChange).toHaveBeenLastCalledWith('instructions', value)
})

it.each([
  ['- one\n- two\n- three', 'one', '- two\n- three'],
  ['- one\n- two\n- three', 'two', '- one\n- three'],
  ['- one\n- two\n- three', 'three', '- one\n- two'],
  ['1. one\n2. two\n3. three', 'one', '1. two\n2. three'],
  ['1. one\n2. two\n3. three', 'two', '1. one\n2. three'],
  ['1. one\n2. two\n3. three', 'three', '1. one\n2. two'],
  ['- one\n  - sub\n- two', 'sub', '- one\n- two'],
  ['- one', 'one', ''],
])('omits the cleared item from %s before saving', (list, cleared, remaining) => {
  const { editor, onChange, unmount } = renderEditor(`Steps:\n\n${list}\n\nAfter.`)
  act(() => {
    editor.state.doc.descendants((node, position) => {
      if (node.isText && node.text === cleared) editor.view.dispatch(editor.state.tr.delete(position, position + cleared.length))
    })
  })
  const source = onChange.mock.lastCall![1] as string
  expect(source).toBe(`Steps:\n\n${remaining}\n\nAfter.`)
  unmount()
  renderEditor(source)
  expect(screen.getByRole('textbox', { name: 'Instructions' }).textContent).toBe(`Steps:${remaining.replace(/^\s*(?:-|\d+\.) /gm, '').replace(/\n/g, '')}After.`)
  expect(screen.queryAllByRole('listitem').map((item) => item.textContent)).toEqual(remaining ? remaining.split('\n').map((item) => item.replace(/^(?:-|\d+\.) /, '')) : [])
})

it.each(['important now', 'This is very'])('keeps Bold across the italic edge in %s as Markdown', (selection) => {
  const { editor, onChange, unmount } = renderEditor('This is *very important* now.')
  const from = 1 + editor.state.doc.textContent.indexOf(selection)
  act(() => { editor.commands.setTextSelection({ from, to: from + selection.length }) })
  fireEvent.click(within(screen.getByRole('toolbar', { name: 'Formatting' })).getByRole('button', { name: 'Bold' }))
  const source = onChange.mock.lastCall![1] as string
  expect(source).not.toMatch(/<\/?(?:strong|em)>/)
  unmount()
  const { editor: reopened } = renderEditor(source)
  expect(screen.getByRole('textbox', { name: 'Instructions' })).toBeTruthy()
  expect(reopened.state.doc.textContent).toBe('This is very important now.')
  for (const [index, character] of Array.from(selection).entries()) {
    if (character !== ' ') expect(reopened.state.doc.nodeAt(from + index)?.marks.some((mark) => mark.type.name === 'bold')).toBe(true)
  }
})

it('keeps XML paragraphs literal through mark commands and text edits', () => {
  const value = '<role>\nYou are a reviewer.\n</role>'
  const { editor, onChange, unmount } = renderEditor(value)
  const from = 1 + editor.state.doc.textContent.indexOf('reviewer')
  act(() => { editor.commands.setTextSelection({ from, to: from + 8 }) })
  for (const name of ['Heading', 'Bold', 'List', 'Code', 'Link']) {
    expect(within(screen.getByRole('toolbar', { name: 'Formatting' })).getByRole('button', { name })).toHaveProperty('disabled', true)
  }
  act(() => { editor.commands.toggleBold() })
  expect(editor.state.doc.rangeHasMark(from, from + 8, editor.schema.marks.bold!)).toBe(false)
  expect(onChange).not.toHaveBeenCalled()
  act(() => { editor.view.dispatch(editor.state.tr.insertText('*.py ', from)) })
  const source = value.replace('reviewer', '*.py reviewer')
  expect(onChange).toHaveBeenLastCalledWith('instructions', source)
  unmount()
  expect(renderEditor(source).editor.state.doc.textContent).toBe(source)
})

it.each([
  [' **ever**', 'Never'],
  ['`now`', 'Ask first.'],
  ['# ', ''],
])('keeps %s typed inside an XML section as plain text', (text, after) => {
  const section = '<rules>\n- Never merge.\n- Ask first.\n</rules>'
  const { editor, onChange, unmount } = renderEditor(`Intro.\n\n${section}\n\nOutro.`)
  const offset = after ? section.indexOf(after) + after.length : 0
  act(() => {
    editor.commands.setTextSelection(editor.state.doc.firstChild!.nodeSize + 1 + offset)
    for (const character of text) {
      const { from, to } = editor.state.selection
      const handled = editor.view.someProp('handleTextInput', (handler) => handler(editor.view, from, to, character, () => editor.state.tr.insertText(character, from, to)))
      if (!handled) editor.view.dispatch(editor.state.tr.insertText(character, from, to))
    }
  })
  const expected = section.slice(0, offset) + text + section.slice(offset)
  expect(editor.state.doc.child(1).type.name).toBe('paragraph')
  expect(editor.state.doc.child(1).textContent).toBe(expected)
  const source = onChange.mock.lastCall![1] as string
  unmount()
  const reopened = renderEditor(source).editor.state.doc
  expect(reopened.childCount).toBe(3)
  expect(reopened.child(1).type.name).toBe('paragraph')
  expect(reopened.child(1).textContent).toBe(expected)
})

it('keeps Enter and a typed list marker inside one XML paragraph', () => {
  const section = '<rules>\n- Never merge.\n- Ask first.\n</rules>'
  const { editor, onChange, unmount } = renderEditor(`Intro.\n\n${section}\n\nOutro.`)
  act(() => { editor.commands.setTextSelection(editor.state.doc.firstChild!.nodeSize + 1 + section.indexOf('\n</rules>')) })
  fireEvent.keyDown(editor.view.dom, { key: 'Enter', code: 'Enter', keyCode: 13 })
  act(() => {
    for (const character of '- Be kind.') {
      const { from, to } = editor.state.selection
      const handled = editor.view.someProp('handleTextInput', (handler) => handler(editor.view, from, to, character, () => editor.state.tr.insertText(character, from, to)))
      if (!handled) editor.view.dispatch(editor.state.tr.insertText(character, from, to))
    }
  })
  const source = `Intro.\n\n${section.replace('first.', 'first.\n- Be kind.')}\n\nOutro.`
  expect(onChange).toHaveBeenLastCalledWith('instructions', source)
  const document = editor.state.doc.toJSON()
  expect(editor.state.doc.childCount).toBe(3)
  unmount()
  expect(renderEditor(source).editor.state.doc.toJSON()).toEqual(document)
})

it.each([
  ['strike', '~', 'old', '~ new', '\\~~~old~~\\~ new'],
  ['bold', 'x *', 'y', '* z', 'x \\***y**\\* z'],
  ['code', 'run `', 'npm', '` now', 'run \\``npm`\\` now'],
])('keeps literal delimiters next to %s marks after reopening', (mark, before, marked, after, expected) => {
  const { editor, onChange, unmount } = renderEditor('Placeholder.\n\nOutro paragraph stays.')
  act(() => {
    editor.commands.insertContentAt({ from: 1, to: 1 + 'Placeholder.'.length }, [
      { type: 'text', text: before },
      { type: 'text', text: marked, marks: [{ type: mark }] },
      { type: 'text', text: after },
    ])
  })
  const source = onChange.mock.lastCall![1] as string
  expect(source).toBe(`${expected}\n\nOutro paragraph stays.`)
  const document = editor.state.doc.toJSON()
  unmount()
  expect(renderEditor(source).editor.state.doc.toJSON()).toEqual(document)
})

it('keeps a processing instruction inside an inline XML tag pair without a backslash', () => {
  const value = 'Reply in <answer></answer> tags.'
  const { editor, onChange, unmount } = renderEditor(value)
  act(() => { editor.view.dispatch(editor.state.tr.insertText('<?', 1 + value.indexOf('</answer>'))) })
  const source = value.replace('</answer>', '<?</answer>')
  expect(onChange).toHaveBeenLastCalledWith('instructions', source)
  const document = editor.state.doc.toJSON()
  unmount()
  expect(renderEditor(source).editor.state.doc.toJSON()).toEqual(document)
})

it.each(['`', '[', ']'])('keeps %s inserted in link text after reopening', (character) => {
  const { editor, onChange, unmount } = renderEditor('See [the docs](https://example.com)')
  act(() => { editor.view.dispatch(editor.state.tr.insertText(`&${character}`, 9)) })
  const source = onChange.mock.lastCall![1] as string
  expect(source).toBe(`See [the &\\${character}docs](https://example.com)`)
  const document = editor.state.doc.toJSON()
  unmount()
  expect(renderEditor(source).editor.state.doc.toJSON()).toEqual(document)
})

it.each<[string, number, string, string]>([
  ['An *important* note.', 6, '&*', 'An *im&\\*portant* note.'],
  ['Before *em*.', 8, '&\\', 'Before &\\\\*em*.'],
  ['Before *em*.', 8, `&${'\\'.repeat(2)}`, `Before &${'\\'.repeat(4)}*em*.`],
])('keeps delimiters separate when editing %s', (value, position, text, expected) => {
  const { editor, onChange, unmount } = renderEditor(value)
  act(() => { editor.view.dispatch(editor.state.tr.insertText(text, position)) })
  expect(onChange).toHaveBeenLastCalledWith('instructions', expected)
  const document = editor.state.doc.toJSON()
  unmount()
  expect(renderEditor(expected).editor.state.doc.toJSON()).toEqual(document)
})

it.each([
  ['<!-- note', '\\<!-- note'],
  ['<?php echo 1; ?>', '<?php echo 1; ?>'],
  ['<!DOCTYPE html>', '<!DOCTYPE html>'],
  ['<![CDATA[x]]>', '<![CDATA[x]]>'],
  ['Keep <kbd>Ctrl</kbd>, <b>bold</b>, &amp;, *stars*, _em_, [a](b), `code` and \\*.', 'Keep \\<kbd>Ctrl\\</kbd>, \\<b>bold\\</b>, \\&amp;, \\*stars*, \\_em_, \\[a](b), \\`code` and \\\\*.'],
  ['Only review files matching *.py and *.ts.', 'Only review files matching *.py and *.ts.'],
  ['Run `npm test` first.', 'Run \\`npm test` first.'],
  ['[a]: http://x', '\\[a]: [http://x](http://x)'],
  ['-', '\\-'], ['+', '\\+'], ['--', '\\--'],
  ['=', '\\='], ['===', '\\==='], ['***', '\\***'], ['___', '\\___'],
])('keeps literal syntax visible after reopening: %s', (text, expected) => {
  const { editor, onChange, unmount } = renderEditor('')
  act(() => {
    editor.commands.insertContent({ type: 'text', text })
    editor.commands.splitBlock()
    editor.commands.insertContent('Next paragraph.')
  })
  const source = onChange.mock.lastCall![1] as string
  expect(source).toBe(`${expected}\n\nNext paragraph.`)
  const document = editor.state.doc.toJSON()
  unmount()
  expect(renderEditor(source).editor.state.doc.toJSON()).toEqual(document)
})

it.each(['    Four spaces', '\tTab start'])('drops paragraph indentation without creating a code block: %s', (text) => {
  const { editor, onChange, unmount } = renderEditor('')
  act(() => { editor.commands.insertContent({ type: 'text', text }) })
  const source = onChange.mock.lastCall![1] as string
  expect(source).toBe(text.trimStart())
  unmount()
  const reopened = renderEditor(source).editor.state.doc
  expect(reopened.firstChild?.type.name).toBe('paragraph')
  expect(reopened.textContent).toBe(text.trimStart())
})

it.each(['edit', 'paste'] as const)('keeps backtick fences inside a code block after %s and reopen', (action) => {
  const value = 'Intro.\n\n````md\n```\ninner\n```\n````\n\nOutro.'
  const { editor, onChange, unmount } = renderEditor(value)
  const position = editor.state.doc.firstChild!.nodeSize + 1
  act(() => { editor.view.dispatch(editor.state.tr.insertText(action === 'edit' ? 'X' : '`````\npasted\n`````\n', position)) })
  const source = onChange.mock.lastCall![1] as string
  expect(source).toContain(action === 'edit' ? '````md\nX```' : '``````md\n`````')
  const document = editor.state.doc.toJSON()
  expect(editor.state.doc.childCount).toBe(3)
  unmount()
  expect(renderEditor(source).editor.state.doc.toJSON()).toEqual(document)
})

it('keeps a typed glob literal and uses backticks for inline code', () => {
  const { editor, onChange, unmount } = renderEditor('')
  act(() => {
    for (const character of 'For *.py files, run `npm test` first.') {
      const { from, to } = editor.state.selection
      const handled = editor.view.someProp('handleTextInput', (handler) => handler(editor.view, from, to, character, () => editor.state.tr.insertText(character, from, to)))
      if (!handled) editor.view.dispatch(editor.state.tr.insertText(character, from, to))
    }
  })
  const source = onChange.mock.lastCall![1] as string
  expect(source).toBe('For *.py files, run `npm test` first.')
  expect(editor.state.doc.firstChild?.child(1).marks[0]?.type.name).toBe('code')
  const document = editor.state.doc.toJSON()
  unmount()
  expect(renderEditor(source).editor.state.doc.toJSON()).toEqual(document)
})

it.each(['- one', '+ one', '* one', '# not a heading', '## not a heading', '> not a quote', '>quote', '1. not a list', '1) not a list', '---', '=', '===', '-', '--', '***', '___', '```', '~~~'])('reopens a hard break followed by %s unchanged', (marker) => {
  const { editor, onChange, unmount } = renderEditor('')
  act(() => {
    editor.commands.insertContent('Options:')
    editor.commands.setHardBreak()
    editor.commands.insertContent({ type: 'text', text: marker })
    editor.commands.setHardBreak()
    editor.commands.insertContent({ type: 'text', text: '# not a heading' })
  })
  const source = onChange.mock.lastCall![1] as string
  const document = editor.state.doc.toJSON()
  unmount()
  expect(renderEditor(source).editor.state.doc.toJSON()).toEqual(document)
})

it.each([1, 2, 3, 4, 5, 6])('turns heading %s into a paragraph with the Heading button', (level) => {
  const { editor, onChange } = renderEditor(`${'#'.repeat(level)} Title`)
  act(() => { editor.commands.setTextSelection(1) })
  const heading = within(screen.getByRole('toolbar', { name: 'Formatting' })).getByRole('button', { name: 'Heading' })
  expect(heading.getAttribute('aria-pressed')).toBe('true')
  fireEvent.click(heading)
  expect(onChange).toHaveBeenLastCalledWith('instructions', 'Title')
  expect(heading.getAttribute('aria-pressed')).toBe('false')
})

it('inserts a linked URL when Link has no selected text', () => {
  vi.spyOn(window, 'prompt').mockReturnValue('https://example.com')
  const { onChange } = renderEditor('')
  fireEvent.click(within(screen.getByRole('toolbar', { name: 'Formatting' })).getByRole('button', { name: 'Link' }))
  expect(onChange).toHaveBeenLastCalledWith('instructions', '[https://example.com](https://example.com)')
  expect(screen.getByRole('link')).toHaveProperty('textContent', 'https://example.com')
})

it('preserves untouched blocks between two separate edits', () => {
  const middle = '\n\n*   Keep every word.\n\n<role>\nYou are X.\n</role>\n\n#### Deep heading\n\n'
  const value = `First.${middle}Last.\n`
  const { editor, onChange } = renderEditor(value)
  act(() => { editor.view.dispatch(editor.state.tr.insertText('X', 1)) })
  act(() => { editor.view.dispatch(editor.state.tr.insertText('Y', editor.state.doc.content.size - 1)) })
  expect(onChange).toHaveBeenLastCalledWith('instructions', `XFirst.${middle}Last.Y\n`)
  act(() => { editor.view.dispatch(editor.state.tr.delete(1, 2)) })
  expect(onChange).toHaveBeenLastCalledWith('instructions', `First.${middle}Last.Y\n`)
})

it('preserves an untouched block between two edits when another block repeats', () => {
  const { editor, onChange } = renderEditor('## Example\n\n_a_\n\n## Example\n\nb')
  act(() => { editor.view.dispatch(editor.state.tr.insertText('2', editor.state.doc.content.size - 1)) })
  act(() => { editor.view.dispatch(editor.state.tr.insertText(' 1', editor.state.doc.firstChild!.nodeSize - 1)) })
  expect(onChange).toHaveBeenLastCalledWith('instructions', '## Example 1\n\n_a_\n\n## Example\n\nb2')
})

it('keeps an XML closing tag without a backslash after an edit in its paragraph', () => {
  const value = '<instructions>\nFirst paragraph.\n\nSecond paragraph.\n</instructions>'
  const { editor, onChange, unmount } = renderEditor(value)
  act(() => { editor.view.dispatch(editor.state.tr.insertText('X', editor.state.doc.firstChild!.nodeSize + 1)) })
  const source = value.replace('Second', 'XSecond')
  expect(onChange).toHaveBeenLastCalledWith('instructions', source)
  const document = editor.state.doc.toJSON()
  unmount()
  expect(renderEditor(source).editor.state.doc.toJSON()).toEqual(document)
})

it('keeps a backtick inside inline code after an edit in its paragraph', () => {
  const value = 'Use ``a`b`` here.'
  const { editor, onChange, unmount } = renderEditor(value)
  act(() => { editor.view.dispatch(editor.state.tr.insertText('X', 1)) })
  expect(onChange).toHaveBeenLastCalledWith('instructions', `X${value}`)
  const document = editor.state.doc.toJSON()
  unmount()
  expect(renderEditor(`X${value}`).editor.state.doc.toJSON()).toEqual(document)
})

it('preserves reference definitions between edited paragraphs', () => {
  const middle = '\n\n[g]: https://example.com\n\n'
  const { editor, onChange } = renderEditor(`First.${middle}Last.\n`)
  act(() => { editor.view.dispatch(editor.state.tr.insertText('X', 1)) })
  act(() => { editor.view.dispatch(editor.state.tr.insertText('Y', editor.state.doc.content.size - 1)) })
  expect(onChange).toHaveBeenLastCalledWith('instructions', `XFirst.${middle}Last.Y\n`)
})

it('allows source repair after a parse that cannot be edited safely', () => {
  const { onChange } = renderEditor(cases.tasks!)
  fireEvent.change(screen.getByRole('textbox', { name: 'Instructions in Markdown' }), { target: { value: '- todo\n- done\n' } })
  expect(screen.getByRole('button', { name: 'Markdown' })).toHaveProperty('disabled', false)
  fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
  expect(screen.getAllByRole('listitem')).toHaveLength(2)
  expect(onChange).toHaveBeenCalledTimes(1)
})

it('keeps adjacent paragraphs separate when a heading becomes text', () => {
  const { editor, onChange, unmount } = renderEditor('# Title\nBody.\n')
  act(() => { editor.commands.setTextSelection(1) })
  fireEvent.click(within(screen.getByRole('toolbar', { name: 'Formatting' })).getByRole('button', { name: 'Heading' }))
  const document = editor.state.doc.toJSON()
  const source = onChange.mock.lastCall![1] as string
  expect(source).toBe('Title\n\nBody.\n')
  unmount()
  expect(renderEditor(source).editor.state.doc.toJSON()).toEqual(document)
})

it.each(['start', 'end'] as const)('keeps the existing blocks when a new paragraph is added at the %s', (position) => {
  const value = '## Title\n*   Keep this.\n'
  const { editor, onChange, unmount } = renderEditor(value)
  act(() => {
    editor.commands.insertContentAt(position === 'start' ? 0 : editor.state.doc.content.size, { type: 'paragraph', content: [{ type: 'text', text: 'New paragraph.' }] })
  })
  const source = onChange.mock.lastCall![1] as string
  expect(source).toContain(value)
  const document = editor.state.doc.toJSON()
  unmount()
  expect(renderEditor(source).editor.state.doc.toJSON()).toEqual(document)
})
