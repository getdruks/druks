import { Bot, FileText, MessageCircleQuestionMark, Plug, Terminal, Workflow } from 'lucide-react'

import type { WorkflowCheck, WorkflowEvents, WorkflowMap, WorkflowValue } from '../api/types'
import { hasUnclearRead, insertItem, listTexts, readWorkflow, RUN_VALUES, scriptReads, templateReads, writeValue, type FileStep, type StartKind, type WorkflowDraft } from './workflowFile'
import { workflowLabel } from './workflows'

export type Panel = 'setup' | 'start' | `add-${number}` | number
/** The place in the list where the panel ``add-2`` adds a step. */
export const addIndex = (panel: Panel) => Number(String(panel).replace('add-', ''))
export type Problem = { panel: Panel | null, field: string, message: string, wrong: boolean }

export function canAsk({ type, many, fields, choices, value }: WorkflowValue) {
  if (fields?.length) return Boolean(many)
  if (!type) return Boolean(choices?.length || value)
  return type === 'text' || (type === 'markdown' && !many)
}

const isTyped = ({ type, fields, choices }: WorkflowValue) => Boolean(type || fields || choices)

export function condition(value: WorkflowValue) {
  const name = workflowLabel(value.name)
  return value.type === 'boolean' ? `If “${name}” is yes` : `If there is a “${name}”`
}

export const STEP_KINDS = {
  agent: { Icon: Bot, label: 'Agent', help: 'It reads, decides or writes.' },
  script: { Icon: Terminal, label: 'Script', help: 'It runs a command, with no AI.' },
  question: { Icon: MessageCircleQuestionMark, label: 'Question', help: 'It waits until you answer.' },
  shared: { Icon: Workflow, label: 'Shared step or workflow', help: 'It runs something that you made before.' },
  call: { Icon: Plug, label: 'Service', help: null },
  values: { Icon: FileText, label: 'Results', help: null },
}

function stepKind(step: FileStep): keyof typeof STEP_KINDS {
  if (step.instruction !== undefined) return 'agent'
  if (step.run !== undefined) return 'script'
  if (step.ask) return 'question'
  if (step.uses !== undefined) return 'shared'
  if (step.call !== undefined) return 'call'
  return 'values'
}

function getStartKind({ onEvent, onSchedule, onWorkflowFinished, onDemand }: WorkflowDraft['runs']): StartKind | null {
  if (Object.keys(onEvent ?? {}).length) return 'onEvent'
  if (onSchedule !== undefined) return 'onSchedule'
  if (onWorkflowFinished?.length) return 'onWorkflowFinished'
  return onDemand ? 'onDemand' : null
}

/** What the panels show of a file: each step with the values that it can read, and what
 * the start gives. */
export function workflowSteps(file: WorkflowDraft, events: WorkflowEvents, map: WorkflowMap) {
  const { runs, inputs, instructions } = file
  const ownNames = [...RUN_VALUES, 'answers']
  const eventNames = Object.keys(runs.onEvent ?? {})
  const previousNames = runs.onWorkflowFinished ?? []
  const hasManyStarts = eventNames.length + previousNames.length + Number(runs.onSchedule !== undefined) > 1
  const event = eventNames.length === 1 ? events[eventNames[0]!] ?? null : null
  const previous = map[`Workflow:${previousNames[0]}`]
  const supplied = event
    ? event.inputs.filter((input) => !ownNames.includes(input.name)
      && !inputs.some((entry) => entry.name === input.name && entry.type === 'agent'))
    : previous ? [...previous.inputs, ...previous.outputs].map((entry) => ({ ...entry, optional: true })) : []
  const signIn = event?.signIn
  const files = Object.values(map).filter((part) => part.file && !part.problems
    && (part.kind === 'Step' || part.kind === 'Workflow' && part.name !== file.name
      && !Object.keys(part.workflows[0]?.runs.onEvent ?? {}).some((name) => events[name]?.signIn)))
  const values = new Map([...supplied, ...inputs].map((entry) => [entry.name, entry]))
  const names = [...ownNames, ...values.keys()]
  const available = () => [...values.values()].filter((entry) => !signIn || entry.type !== signIn.slug)
  const given = new Set<string>()
  const steps = file.steps.map((step, index) => {
    const instructionIndex = instructions.findIndex((item) => item.name === step.instruction)
    const instruction = instructions[instructionIndex]
    const used = files.find((part) => part.name === step.uses)
    const known = available()
    const reads: Record<string, string[]> = { needs: step.needs ?? [], ask: step.ask ?? [] }
    const prompt = instruction?.prompt ?? ''
    reads.prompt = templateReads(prompt)
    reads.run = scriptReads(step.run ?? '')
    reads.with = listTexts(step.with).flatMap(([, value]) => templateReads(value))
    const answers = instruction?.outputs ?? []
    const results = [...(step.outputs ?? []), ...answers]
    reads.outputs = [
      ...(step.outputs ?? []).flatMap((entry) => templateReads(entry.value ?? '')),
      ...answers.flatMap((entry) => templateReads(entry.value ?? ''))
        .filter((name) => !answers.some((entry) => !entry.value && entry.name === name)),
    ]
    const references = [...Object.values(reads).flat(), ...(used?.inputs.map((input) => input.name) ?? [])]
      .filter((name) => !given.has(name))
    const missing = Object.entries(reads).flatMap(([field, names]) => {
      const lost = names.find((name) => !values.has(name.split('.')[0]!) && !RUN_VALUES.includes(name))
      return lost ? [{ field, name: lost }] : []
    })
    // Each output of a workflow that a forEach step calls is a list, one value for each call.
    const called = (used?.outputs ?? []).map((output) => (step.forEach ? { ...output, many: true } : output))
    for (const result of [...results, ...called]) {
      names.push(result.name)
      given.add(result.name)
      const typed = file.outputs.find((output) => output.name === result.name && isTyped(output))
      values.set(result.name, isTyped(result) ? result : typed ?? result)
    }
    if (step.ask?.length) values.set('answers', { name: 'answers', type: 'answers' })
    return {
      step, index, kind: stepKind(step), known, instruction, instructionIndex, used, prompt,
      missing, references, title: step.name ? workflowLabel(step.name) : 'Step with no name',
    }
  })
  const taken = [...names, ...file.steps.map((step) => step.name), ...file.outputs.map((entry) => entry.name)]
  return { file, steps, names, taken, event, eventNames, previousNames, startKind: getStartKind(runs), hasManyStarts, supplied, files, map, finalValues: available() }
}

export type WorkflowSteps = ReturnType<typeof workflowSteps>
export type StepRow = WorkflowSteps['steps'][number]

/** The steps and the workflows that can still have the old ``name`` after ``renameValue``: a script
 * that has the word, also the one that prints the value, a shared step that takes it, a workflow
 * that uses this one, and a workflow that runs after it. ``giver`` is the step that gives the
 * value. An input has none. */
export function possibleReaders({ file, steps, map }: WorkflowSteps, name: string, giver?: number) {
  const scripts = steps.slice(giver)
    .filter(({ step, used }) => hasUnclearRead(step.run, name) || used?.inputs.some((input) => input.name === name))
    .map(({ step }) => step.name ?? '')
  const isPublic = giver === undefined || file.outputs.some((output) => output.name === name)
  const files = Object.values(map).filter((part) => isPublic && part.workflows.some(({ runs, steps }) =>
    Object.values(steps).includes(`Workflow:${file.name}`)
    || (runs.onWorkflowFinished?.includes(file.name ?? '') && (part.kind === 'App' || part.inputs.some((input) => input.name === name)))))
  return [...scripts, ...files.map((part) => part.name)].map(workflowLabel)
}

/** The text after a change of the start, with the inputs that the new start can fill. An input that
 * nothing fills any more goes away, so that its readers show it. */
function fitInputs(text: string, before: WorkflowSteps, after: WorkflowSteps) {
  const { inputs, runs, steps } = after.file
  const signIn = after.event?.signIn
  const oldSignIn = before.event?.signIn
  const runsAfter = after.previousNames.length > 0
  const hasOnlyForm = !after.event && !runsAfter && runs.onSchedule === undefined
  const mapped = Object.values(runs.onEvent ?? {}).flatMap((entry) => Object.keys(entry.inputs ?? {}))
  let next = text
  // From the last one, so that a removal does not move the inputs that are left.
  for (let index = inputs.length - 1; index >= 0; index--) {
    const { name, type, optional } = inputs[index]!
    if (signIn && type === signIn.slug) continue
    const isGiven = mapped.includes(name) || after.supplied.some((entry) => entry.name === name)
    const wasGiven = before.file.runs.onDemand || before.supplied.some((entry) => entry.name === name)
    const isLost = wasGiven && !isGiven && !runs.onDemand
      // The form cannot tell whether such a script reads it.
      && !steps.some((step) => hasUnclearRead(step.run, name))
    // The new sign-in takes the name ``account``.
    if (isLost || (oldSignIn && type === oldSignIn.slug) || (signIn && name === 'account')) {
      next = writeValue(next, ['inputs', index], null)
    } else if (!optional && !hasOnlyForm && (runsAfter || !isGiven)) {
      next = writeValue(next, ['inputs', index, 'optional'], true)
    }
  }
  return signIn && !inputs.some((input) => input.type === signIn.slug)
    ? insertItem(next, ['inputs'], { name: 'account', type: signIn.slug }, 0) : next
}

/** The text of ``after`` with an input for each value of the start that the edit made a step read.
 * A value that a step read before, with no input, is not of this edit. */
export function declareInputs(text: string, before: WorkflowSteps, after: WorkflowSteps) {
  if (after.hasManyStarts) return text
  const isSameStart = JSON.stringify(before.file.runs) === JSON.stringify(after.file.runs)
  let next = isSameStart ? text : fitInputs(text, before, after)
  const declared = readWorkflow(next)!.inputs.map((input) => input.name)
  const isRead = ({ steps }: WorkflowSteps, name: string) => steps.some((step) => step.references.includes(name))
  for (const { name, type, many, optional, fields, choices } of after.supplied) {
    const wasRead = isRead(before, name) && before.supplied.some((entry) => entry.name === name)
    if (wasRead || !isRead(after, name) || declared.includes(name)) continue
    next = insertItem(next, ['inputs'], {
      name, ...(fields || choices ? { fields, choices } : { type: type ?? 'text' }),
      ...(many && { many }), ...(optional && { optional }),
    })
  }
  return next
}

export function firstSentence(message: string) {
  const [sentence, ...rest] = message.split('. ')
  return rest.length ? `${sentence}.` : message
}

/** The field of the name or the type of a value in a list, such as ``outputs-0-name``. */
export function valueField(list: string, index: string | number, key: string) {
  return [list, index, key].join('-')
}

/** The panels and the field that show a problem at ``path``. A problem of an instruction shows at
 * each step that uses it. */
function findPlaces(path: string, { file, steps }: WorkflowSteps): { panels: Panel[], field: string } {
  const [key, index, field, entry, property] = path.split('.')
  const isOfValue = field === 'outputs' && (property === 'name' || property === 'type')
  const nowhere = { panels: [], field: path }
  switch (key) {
    case 'name': case 'description': case 'agent':
      return { panels: ['setup'], field: path }
    case 'runs':
      if (!index || index === 'onDemand') return { panels: ['start'], field: 'runs' }
      return ['onEvent', 'onSchedule', 'onWorkflowFinished'].includes(index) ? { panels: ['start'], field: index } : nowhere
    case 'inputs':
      if (!file.runs.onDemand) return nowhere
      return { panels: ['start'], field: field === 'name' || field === 'type' ? valueField(key, index!, field) : key }
    case 'steps':
      if (!steps.length) return { panels: ['add-0'], field: path }
      if (!steps[Number(index)]) return nowhere
      if (isOfValue) return { panels: [Number(index)], field: valueField(field, entry!, property!) }
      return { panels: [Number(index)], field: field === 'instruction' ? 'prompt' : field ?? 'step' }
    case 'instructions': {
      if (!index) return nowhere
      const panels = steps.filter((row) => row.instructionIndex === Number(index)).map((row) => row.index)
      return { panels, field: isOfValue ? valueField(field, entry!, property!) : field ?? 'prompt' }
    }
    default:
      return nowhere
  }
}

/** What is left to do and what is wrong, each with the panel and the field that show it.
 * ``checked`` is what the server refuses. */
export function stepProblems(workflow: WorkflowSteps, checked: WorkflowCheck['problems']) {
  const { file, steps } = workflow
  const problems: Problem[] = []
  function add(panel: Panel | null, field: string, message: string, wrong = false) {
    problems.push({ panel, field, message, wrong })
  }
  if (!file.name?.trim()) add('setup', 'name', 'Give the workflow a name.')
  if (!steps.length) add('add-0', 'steps', 'Add a step.')
  for (const { index, step, kind, prompt, instruction, missing } of steps) {
    if (!step.name?.trim()) add(index, 'name', 'Give the step a name.')
    if (kind === 'agent' && !prompt.trim() && !instruction?.skills?.length) add(index, 'prompt', 'Say what the agent does.')
    if (kind === 'script' && !step.run?.trim()) add(index, 'run', 'Write the command.')
    if (kind === 'question' && !step.ask?.length) add(index, 'ask', 'Choose what you see before you answer.')
    if (kind === 'shared' && !step.uses) add(index, 'uses', 'Choose a shared step or workflow.')
    for (const { field, name } of missing) {
      add(index, field, `No step above gives ${workflowLabel(name)}. Remove it, or add it to a step above.`, true)
    }
  }
  const local = problems.slice()
  for (const { path, message } of checked) {
    const reason = path && message.startsWith(`${path}: `) ? message.slice(path.length + 2) : message
    const { panels, field } = path ? findPlaces(path, workflow) : { panels: [], field: 'yaml' }
    for (const panel of panels.length ? panels : [null]) {
      const isCovered = local.some((item) => item.panel === panel && (item.field === field || (field === 'step' && !item.wrong)))
      if (!isCovered) add(panel, field, reason, true)
    }
  }
  return problems
}
