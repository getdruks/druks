import { isAlias, isMap, isNode, isPair, isScalar, isSeq, parseDocument, stringify, visit, type Document, type Node, type YAMLMap, type YAMLSeq } from 'yaml'

import type { WorkflowEventChoice, WorkflowManifest, WorkflowValue } from '../api/types'

export type FilePath = (string | number)[]
export type StartKind = 'onEvent' | 'onSchedule' | 'onWorkflowFinished' | 'onDemand'
type Instruction = { name: string, prompt?: string, outputs?: WorkflowValue[], skills?: string[] }
export type FileStep = WorkflowManifest['steps'][number] & {
  with?: Record<string, unknown>
  outputs?: WorkflowValue[]
  needs?: string[]
  access?: string[]
}

export interface WorkflowDraft {
  name?: string
  description?: string
  agent?: string
  runs: NonNullable<WorkflowManifest['runs']>
  inputs: WorkflowValue[]
  outputs: WorkflowValue[]
  needs?: string[]
  instructions: Instruction[]
  steps: FileStep[]
}

const documentOf = (text: string) => parseDocument(text, { version: '1.1', keepSourceTokens: true })

function isMapping(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && Object.getPrototypeOf(value) === Object.prototype
}

function isTextList(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item) => typeof item === 'string')
}

function isValueList(value: unknown): value is WorkflowValue[] {
  return Array.isArray(value) && value.every((item) => isMapping(item)
    && typeof item.name === 'string'
    && (item.type == null || typeof item.type === 'string')
    && (item.value == null || typeof item.value === 'string')
    && (item.many === undefined || typeof item.many === 'boolean')
    && (item.optional === undefined || typeof item.optional === 'boolean')
    && (item.choices === undefined || isTextList(item.choices))
    && (item.fields === undefined || isValueList(item.fields)))
}

function hasOnly(item: Record<string, unknown>, keys: string[], isRight: (value: unknown) => boolean) {
  return keys.every((key) => item[key] === undefined || isRight(item[key]))
}

const isText = (value: unknown) => typeof value === 'string'
const isTextOrEmpty = (value: unknown) => value === null || isText(value)

function isRuns(value: unknown) {
  return isMapping(value)
    && hasOnly(value, ['onDemand'], (start) => typeof start === 'boolean')
    && hasOnly(value, ['onSchedule'], isText)
    && hasOnly(value, ['onWorkflowFinished'], isTextList)
    && hasOnly(value, ['onEvent'], (events) => isMapping(events) && Object.values(events).every(isMapping))
}

function isInstruction(value: unknown) {
  return isMapping(value) && isText(value.name)
    && hasOnly(value, ['prompt'], isTextOrEmpty)
    && hasOnly(value, ['skills'], isTextList)
    && hasOnly(value, ['outputs'], isValueList)
}

function isStep(value: unknown) {
  return isMapping(value)
    && hasOnly(value, ['name', 'instruction', 'run', 'uses', 'call'], isText)
    && hasOnly(value, ['ask', 'access', 'needs'], isTextList)
    && hasOnly(value, ['with'], isMapping)
    && hasOnly(value, ['outputs'], isValueList)
}

/** An anchor, an alias, a merge or a key that is no text. An edit by position can break them. */
function hasUnsupportedYaml(document: Document) {
  let isFound = false
  visit(document, (_, node) => {
    const isLink = isAlias(node) || (isNode(node) && 'anchor' in node && Boolean(node.anchor))
    const isOddKey = isPair(node) && (!isScalar(node.key) || !isText(node.key.value) || node.key.value === '<<')
    if (!isLink && !isOddKey) return
    isFound = true
    return visit.BREAK
  })
  return isFound
}

/** The workflow of ``text``, or null when the form cannot show it. */
export function readWorkflow(text: string): WorkflowDraft | null {
  const document = documentOf(text)
  if (document.errors.length || document.get('kind') !== 'Workflow' || hasUnsupportedYaml(document)) return null
  const root: unknown = document.toJS()
  if (!isMapping(root)) return null
  const { runs = {}, inputs = [], outputs = [], steps = [], instructions = [] } = root
  const isShown = isRuns(runs) && isValueList(inputs) && isValueList(outputs)
    && hasOnly(root, ['name', 'agent', 'description'], isTextOrEmpty)
    && hasOnly(root, ['needs'], isTextList)
    && Array.isArray(instructions) && instructions.every(isInstruction)
    && Array.isArray(steps) && steps.every(isStep)
  return isShown ? { ...root, runs, inputs, outputs, steps, instructions } as WorkflowDraft : null
}

const lineStart = (text: string, offset: number) => text.lastIndexOf('\n', offset - 1) + 1
const newline = (text: string) => text.includes('\r\n') ? '\r\n' : '\n'

function afterLine(text: string, offset: number) {
  if (text[offset - 1] === '\n') return offset
  const end = text.indexOf('\n', offset)
  return end < 0 ? text.length : end + 1
}

function inline(value: unknown) {
  return stringify(value, {
    version: '1.1', collectionStyle: 'flow', flowCollectionPadding: false, lineWidth: 0,
    blockQuote: false, doubleQuotedAsJSON: true,
  }).trimEnd()
}

function blockItems(key: string, values: unknown[], indent: number, eol: string) {
  const prefix = eol + ' '.repeat(indent + 2)
  return values.map((value) => prefix + '- ' + listValue(key, value, prefix)).join('')
}

function listValue(key: string, value: unknown, prefix: string) {
  if (key === 'instructions' || key === 'steps') {
    return stringify(value, { version: '1.1', lineWidth: 0 }).trimEnd().replaceAll('\n', prefix + '  ')
  }
  return inline(value)
}

function scalar(value: unknown, indent: number, eol: string, { isFlow, comment = '' }: { isFlow: boolean, comment?: string }) {
  if (typeof value !== 'string' || !value.includes('\n')) return inline(value) + comment
  if (isFlow) return JSON.stringify(value) + comment
  const chomp = !value.endsWith('\n') ? '-' : value.endsWith('\n\n') || value === '\n' ? '+' : ''
  const indicator = /^\n* /.test(value) ? '2' : ''
  const lines = value.replace(/\n$/, '').split('\n')
  return [`|${indicator}${chomp}${comment}`, ...lines.map((line) => line && ' '.repeat(indent + 2) + line)].join(eol)
}

function withComments(text: string, offset: number) {
  let start = lineStart(text, offset)
  const indent = offset - start
  while (start > 0) {
    const previous = lineStart(text, start - 1)
    const line = text.slice(previous, start)
    if (!line.trimStart().startsWith('#') || line.indexOf('#') > indent) break
    start = previous
  }
  return start
}

type ValueRange = [number, number, number?]

function flowItem(text: string, [offset, end]: ValueRange) {
  const line = lineStart(text, offset)
  const start = text.slice(line, offset).trim() ? offset : withComments(text, offset)
  const [, comma, comment] = /^([ \t]*,)?([ \t]*#[^\r\n]*)?/.exec(text.slice(end))!
  const value = text.slice(start, end)
  return {
    start, end: end + (comma?.length ?? 0) + (comment?.length ?? 0),
    value, comma: comma ?? '', comment: comment ?? '',
  }
}

function itemRange(text: string, list: YAMLSeq<Node>, index: number) {
  const [, end] = list.items[index]!.range!
  if (list.srcToken?.type !== 'block-seq') throw new Error('Fix the YAML first.')
  const token = list.srcToken.items[index]!.start.find((part) => part.type === 'seq-item-ind')!
  return { start: withComments(text, token.offset), end: afterLine(text, end) }
}

function withoutFlowItem(text: string, ranges: ValueRange[], index: number) {
  const { start, end, comma } = flowItem(text, ranges[index]!)
  if (start === lineStart(text, start) && !text.slice(end, afterLine(text, end)).trim()) {
    return text.slice(0, start) + text.slice(afterLine(text, end))
  }
  const before = ranges[index - 1]
  if (!comma && before && /^\s*,\s*$/.test(text.slice(before[1], start))) {
    return text.slice(0, before[1]) + text.slice(end)
  }
  return text.slice(0, start) + text.slice(end).replace(/^[ \t]+/, '')
}

/** The first of ``edits`` that gives the file the values that ``change`` gives it. An edit of the text
 * can go wrong, for example when a comment takes in the step after it. When each one does, the
 * library writes the whole file. That keeps the values and the comments, but not all the spaces. */
function rightEdit(text: string, change: (document: Document) => void, ...edits: string[]) {
  const document = documentOf(text)
  change(document)
  const wanted = JSON.stringify(document.toJS())
  return edits.find((edit) => {
    const result = documentOf(edit)
    return !result.errors.length && JSON.stringify(result.toJS()) === wanted
  }) ?? document.toString({ lineWidth: 0 }).replaceAll('\n', newline(text))
}

function removeItem(text: string, path: FilePath, list: YAMLSeq<Node>) {
  const listPath = path.slice(0, -1)
  const index = path.at(-1) as number
  // A workflow needs the key ``steps``, and ``ask`` makes a step a question.
  const isNeeded = ['steps', 'ask'].includes(String(listPath.at(-1)))
  if (list.items.length === 1 && !isNeeded) return writeValue(text, listPath, null)
  const change = (document: Document) => void document.deleteIn(path)
  if (list.flow) return rightEdit(text, change, withoutFlowItem(text, list.items.map((item) => item.range!), index))
  const { start, end } = itemRange(text, list, index)
  const indent = list.range![0] - lineStart(text, list.range![0])
  const empty = list.items.length === 1 ? ' '.repeat(indent || 2) + '[]' + newline(text) : ''
  return rightEdit(text, change, text.slice(0, start) + empty + text.slice(end))
}

function removeKey(text: string, path: FilePath, parent: YAMLMap<Node, Node>, node: Node) {
  const change = (document: Document) => void document.deleteIn(path)
  const index = parent.items.findIndex((item) => item.value === node)
  if (parent.flow) {
    const ranges = parent.items.map<ValueRange>((item) => [item.key.range![0], (item.value ?? item.key).range![1]])
    return rightEdit(text, change, withoutFlowItem(text, ranges, index))
  }
  const key = parent.items[index]!.key.range![0]
  const end = afterLine(text, node.range![1])
  if (parent.items.length === 1) {
    return rightEdit(text, change, text.slice(0, parent.range![0]) + '{}' + newline(text) + text.slice(end))
  }
  const isAfterDash = index === 0 && text.slice(lineStart(text, key), key).trim() === '-'
  return rightEdit(text, change, isAfterDash
    ? text.slice(0, key) + text.slice(parent.items[1]!.key.range![0])
    : text.slice(0, lineStart(text, key)) + text.slice(end))
}

function addKey(text: string, path: FilePath, parent: YAMLMap<Node, Node> | YAMLSeq<Node>, value: unknown) {
  const change = (document: Document) => document.setIn(path, document.createNode(value))
  const key = String(path.at(-1))
  const eol = newline(text)
  const [start, end] = parent.range!
  const indent = start - lineStart(text, start)
  if (parent.flow) {
    const last = parent.items.at(-1)
    const position = last ? (isPair(last) ? last.value ?? last.key : last).range![1] : start + 1
    const pair = `${key}: ${scalar(value, indent, eol, { isFlow: true })}`
    return rightEdit(text, change, text.slice(0, position) + (last ? ', ' : '') + pair + text.slice(position))
  }
  const pair = Array.isArray(value) && isMapping(value[0])
    ? `${key}:${blockItems(key, value, indent, eol)}`
    : `${key}: ${scalar(value, indent, eol, { isFlow: false })}`
  const position = afterLine(text, end)
  const separator = text[position - 1] === '\n' ? '' : eol
  return rightEdit(text, change, text.slice(0, position) + separator + ' '.repeat(indent) + pair + eol + text.slice(position))
}

function replaceValue(text: string, path: FilePath, parent: YAMLMap<Node, Node> | YAMLSeq<Node>, node: Node, value: unknown) {
  const change = (document: Document) => document.setIn(path, document.createNode(value))
  const eol = newline(text)
  const indent = parent.range![0] - lineStart(text, parent.range![0])
  const [from, to] = node.range!
  const old = text.slice(from, to)
  const isBlock = isScalar(node) && node.srcToken?.type === 'block-scalar'
  const hasLines = typeof value === 'string' && value.includes('\n') && !parent.flow
  const trail = hasLines && !isBlock ? text.slice(to).match(/^[ \t]*(?:#[^\r\n]*)?/)![0] : ''
  const comment = isBlock ? old.split(/\r?\n/, 1)[0]!.match(/[ \t]+#.*$/)?.[0] ?? '' : trail
  const space = text[from - 1] === ':' ? ' ' : ''
  const suffix = old.endsWith('\n') || (hasLines && to + trail.length === text.length) ? eol : ''
  const put = (isFlow: boolean) => text.slice(0, from) + space + scalar(value, indent, eol, { isFlow, comment })
    + suffix + text.slice(to + trail.length)
  // A comment with a deeper indent after a block of text would be a part of it. A quoted text
  // on one line has no such end.
  return rightEdit(text, change, put(Boolean(parent.flow)), put(true))
}

/** A null value removes the key or item. A missing parent gets only the new entry. */
export function writeValue(text: string, path: FilePath, value: unknown): string {
  const document = documentOf(text)
  const parentPath = path.slice(0, -1)
  const parent = document.getIn(parentPath, true)
  const node = document.getIn(path, true) as Node | undefined
  if (!node && value === null) return text
  if (node && JSON.stringify(node.toJSON()) === JSON.stringify(value)) return text
  if (!parent) return writeValue(text, parentPath, { [path.at(-1)!]: value })
  if (!isMap<Node, Node>(parent) && !isSeq<Node>(parent)) throw new Error('Fix the YAML first.')
  if (!node) return addKey(text, path, parent, value)
  if (value !== null) return replaceValue(text, path, parent, node, value)
  return isSeq<Node>(parent) ? removeItem(text, path, parent) : removeKey(text, path, parent, node)
}

function insertFlowItem(text: string, list: YAMLSeq<Node>, value: unknown, index: number, change: (document: Document) => void) {
  const eol = newline(text)
  const next = list.items[index]
  const near = next ?? list.items.at(-1)
  if (!near) {
    const position = list.range![0] + 1
    return rightEdit(text, change, text.slice(0, position) + inline(value) + text.slice(position))
  }
  const [from, to] = near.range!
  const item = flowItem(text, near.range!)
  const line = lineStart(text, from)
  const isOnOwnLine = item.start <= line && !text.slice(item.end, afterLine(text, item.end)).trim()
  if (isOnOwnLine) {
    const row = text.slice(line, from) + inline(value)
    return rightEdit(text, change, next
      ? text.slice(0, item.start) + row + ',' + eol + text.slice(item.start)
      : text.slice(0, to) + ',' + item.comment + eol + row + item.comma + text.slice(item.end))
  }
  return rightEdit(text, change, next
    ? text.slice(0, from) + inline(value) + ', ' + text.slice(from)
    : text.slice(0, to) + ', ' + inline(value) + text.slice(to))
}

/** With no ``index``, the item goes to the end of the list. */
export function insertItem(text: string, path: FilePath, value: unknown, index = Infinity) {
  const document = documentOf(text)
  const list = document.getIn(path, true)
  if (!isSeq<Node>(list)) return writeValue(text, path, [value])
  const key = String(path.at(-1))
  const eol = newline(text)
  const [start, end] = list.range!
  const change = (document: Document) => {
    (document.getIn(path) as YAMLSeq).items.splice(index, 0, document.createNode(value))
  }
  const parent = document.getIn(path.slice(0, -1), true)
  // The first item of ``steps: []`` starts a list with one item on each line.
  if (!list.items.length && isMapping(value) && isMap(parent) && !parent.flow) {
    const indent = parent.range![0] - lineStart(text, parent.range![0])
    const next = afterLine(text, end)
    return rightEdit(text, change, text.slice(0, start).trimEnd() + text.slice(end, next).trimEnd()
      + blockItems(key, [value], indent, eol) + eol + text.slice(next))
  }
  if (list.flow) return insertFlowItem(text, list, value, index, change)
  const position = index < list.items.length ? itemRange(text, list, index).start : afterLine(text, end)
  const separator = text[position - 1] === '\n' ? '' : eol
  const indent = ' '.repeat(start - lineStart(text, start))
  const item = indent + '- ' + listValue(key, value, eol + indent)
  return rightEdit(text, change, text.slice(0, position) + separator + item + eol + text.slice(position))
}

export function moveStep(text: string, index: number, direction: -1 | 1) {
  const steps = documentOf(text).get('steps', true)
  if (!isSeq<Node>(steps) || !steps.items[index + direction]) return text
  const first = Math.min(index, index + direction)
  const change = (document: Document) => {
    const { items } = document.get('steps') as YAMLSeq
    items.splice(first, 2, items[first + 1], items[first])
  }
  if (steps.flow) {
    const [from, to] = [steps.items[first]!.range!, steps.items[first + 1]!.range!]
    const left = flowItem(text, from)
    const right = flowItem(text, to)
    return rightEdit(text, change,
      text.slice(0, left.start) + right.value + left.comma + right.comment
        + text.slice(left.end, right.start) + left.value + right.comma + left.comment + text.slice(right.end),
      // With two steps on one line, the comments stay where they are.
      text.slice(0, from[0]) + text.slice(to[0], to[1]) + text.slice(from[1], to[0])
        + text.slice(from[0], from[1]) + text.slice(to[1]))
  }
  const left = itemRange(text, steps, first)
  const right = itemRange(text, steps, first + 1)
  const eol = text[right.end - 1] === '\n' ? '' : newline(text)
  return rightEdit(text, change, text.slice(0, left.start) + text.slice(right.start, right.end) + eol
    + text.slice(left.end, right.start) + text.slice(left.start, left.end - eol.length) + text.slice(right.end))
}

export function removeStep(text: string, index: number) {
  const { steps, instructions } = readWorkflow(text)!
  const name = steps[index]!.instruction
  const instruction = instructions.findIndex((item) => item.name === name)
  const next = writeValue(text, ['steps', index], null)
  return instruction >= 0 && !steps.some((step, at) => at !== index && step.instruction === name)
    ? writeValue(next, ['instructions', instruction], null) : next
}

export function fileName(words: string, taken: string[], separator = '_') {
  const base = words.normalize('NFKD').toLowerCase().replace(/\p{M}/gu, '').replace(/^[^a-z]+/, '')
    .split(/[^a-z0-9]+/).filter(Boolean).join(separator)
  if (!base) return null
  let name = base
  for (let suffix = 2; taken.includes(name); suffix++) name = `${base}${separator}${suffix}`
  return name
}

export function renameStep(text: string, index: number, name: string | null) {
  const { steps, instructions } = readWorkflow(text)!
  const step = steps[index]!
  let next = writeValue(text, ['steps', index, 'name'], name)
  const instruction = instructions.findIndex((item) => item.name === step.name)
  if (name && step.instruction === step.name && instruction >= 0
    && !steps.some((other, at) => at !== index && other.instruction === step.name)) {
    next = writeValue(next, ['instructions', instruction, 'name'], name)
    next = writeValue(next, ['steps', index, 'instruction'], name)
  }
  return next
}

/** The values that a step can read and that no step gives. */
export const RUN_VALUES = ['started_at', 'since']
export const VALUE_TEMPLATE = /{{[ \t]*workflow\.([a-z][a-z0-9_]*)[ \t]*}}/g
const VALUE_READ = /\bworkflow\.([a-z][a-z0-9_]*)\b/g
const TEMPLATE = /{{[\s\S]*?}}|{%[\s\S]*?%}/g
// With the dot of ``jq .workflow.note``, because ``workflow.note`` alone can be plain text.
const SCRIPT_READ = /\.workflow\.([a-z][a-z0-9_]*)\b/g

export function templateReads(text: string) {
  return (text.match(TEMPLATE) ?? []).flatMap((part) => Array.from(part.matchAll(VALUE_READ), (match) => match[1]!))
}

/** Each text inside ``value``, the ``with`` of a step or a part of it, with its path from ``path``.
 * Each one is a template. */
export function listTexts(value: unknown, path: FilePath = []): [FilePath, string][] {
  if (typeof value === 'string') return [[path, value]]
  if (Array.isArray(value)) return value.flatMap((item, index) => listTexts(item, [...path, index]))
  return isMapping(value) ? Object.entries(value).flatMap(([key, item]) => listTexts(item, [...path, key])) : []
}

export function scriptReads(script: string) {
  return Array.from(script.matchAll(SCRIPT_READ), (match) => match[1]!)
}

/** Whether ``script`` has the word ``name`` outside the reads of ``scriptReads``, as in
 * ``["workflow"]["note"]``. It can be a read or plain text. */
export function hasUnclearRead(script: string | undefined, name: string) {
  return new RegExp(`\\b${name}\\b`).test((script ?? '').replace(SCRIPT_READ, ''))
}

/** The text with another name for a value, also where a later step reads it. ``giver`` is the
 * step that gives the value. An input has none. A name that is ``isShared`` has another giver,
 * and the reads can be of that one. */
export function renameValue(text: string, path: FilePath, name: string, { giver, isShared }: { giver?: number, isShared: boolean }) {
  const old = documentOf(text).getIn([...path, 'name']) as string
  if (old === name) return text
  let next = writeValue(text, [...path, 'name'], name)
  if (isShared) return next
  const { steps, instructions, outputs, needs } = readWorkflow(text)!
  function replace(value: string) {
    const [first, ...fields] = value.split('.')
    return first === old ? [name, ...fields].join('.') : value
  }

  function updateReads(path: FilePath, values: string[] = []) {
    values.forEach((value, index) => {
      if (value !== replace(value)) next = writeValue(next, [...path, index], replace(value))
    })
  }
  function updateText(path: FilePath, value?: string) {
    if (!value) return
    const update = (source: string) => path.at(-1) === 'run'
      ? source.replace(SCRIPT_READ, (_, key) => `.workflow.${replace(key)}`)
      : source.replace(TEMPLATE, (part) => part.replace(VALUE_READ, (_, key) => `workflow.${replace(key)}`))
    const changed = update(value)
    if (changed === value) return
    const node = documentOf(next).getIn(path, true) as Node
    const [start, end] = node.range!
    const body = node.srcToken?.type === 'block-scalar' ? afterLine(next, start) : start
    const original = next.slice(body, end)
    const direct = next.slice(0, body) + update(original) + next.slice(end)
    next = documentOf(direct).getIn(path) === changed ? direct : writeValue(next, path, changed)
  }
  function updateOutputs(path: FilePath, values: WorkflowValue[] = []) {
    values.forEach((value, index) => updateText([...path, 'outputs', index, 'value'], value.value))
  }

  if (giver === undefined) updateReads(['needs'], needs)
  if (path[0] === 'instructions') {
    const index = Number(path[1])
    updateOutputs(['instructions', index], instructions[index]!.outputs)
  }
  steps.forEach((step, index) => {
    if (giver !== undefined && index <= giver) return
    const path = ['steps', index]
    updateReads([...path, 'needs'], step.needs)
    updateReads([...path, 'ask'], step.ask)
    updateText([...path, 'run'], step.run)
    listTexts(step.with, [...path, 'with']).forEach(([place, value]) => updateText(place, value))
    updateOutputs(path, step.outputs)
    const instruction = instructions.findIndex((item) => item.name === step.instruction)
    if (instruction >= 0) {
      const item = instructions[instruction]!
      updateText(['instructions', instruction, 'prompt'], item.prompt)
      updateOutputs(['instructions', instruction], item.outputs)
    }
  })
  outputs.forEach((output, index) => {
    if (output.name === old) next = writeValue(next, ['outputs', index, 'name'], name)
  })
  return next
}

/** The filters of the start that ``event`` has no field for. */
export function lostFilters({ onEvent = {} }: WorkflowDraft['runs'], event?: WorkflowEventChoice) {
  const fields = event?.inputs.map((input) => input.name) ?? []
  return Object.values(onEvent).flatMap((filters) => Object.keys(filters)).filter((name) => !fields.includes(name))
}

function changeEvent(text: string, name: string, lost: string[]) {
  const { key } = (documentOf(text).getIn(['runs', 'onEvent'], true) as YAMLMap<Node, Node>).items[0]!
  const [start, end] = key.range!
  const renamed = rightEdit(text, (document) => {
    (document.getIn(['runs', 'onEvent']) as YAMLMap).items[0]!.key = document.createNode(name)
  }, text.slice(0, start) + inline(name) + text.slice(end))
  return lost.reduce((next, filter) => writeValue(next, ['runs', 'onEvent', name, filter], null), renamed)
}

/** The text with another start. ``event`` is the choice that ``value`` names for ``onEvent``. It
 * keeps the filters on the fields that it has too. */
export function changeStart(text: string, key: StartKind, value: string | boolean, event?: WorkflowEventChoice) {
  const { runs } = readWorkflow(text)!
  const starts: Partial<Record<StartKind, unknown>> = { onEvent: { [String(value)]: {} }, onWorkflowFinished: [value] }
  const hasEvent = Object.keys(runs.onEvent ?? {}).length > 0
  let next = key === 'onEvent' && hasEvent
    ? changeEvent(text, String(value), lostFilters(runs, event))
    : writeValue(text, ['runs', key], starts[key] ?? value)
  for (const other of ['onEvent', 'onSchedule', 'onWorkflowFinished']) {
    if (other !== key && other in runs) next = writeValue(next, ['runs', other], null)
  }
  const hadOnlyForm = !(runs.onEvent || runs.onSchedule || runs.onWorkflowFinished)
  if (key !== 'onDemand' && (event?.signIn || hadOnlyForm)) next = writeValue(next, ['runs', 'onDemand'], null)
  return next
}
