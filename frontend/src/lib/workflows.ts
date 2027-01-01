import { Circle, CircleCheck, CircleDot, CircleHelp, CircleMinus, CircleSlash, CircleX, Clock, Play, Zap } from 'lucide-react'

import { appHome } from '../apps/registry'
import { api } from '../api/client'
import { cronWords, timetable } from './cron'
import type { AgentListEntry, FileState, MappedWorkflow, RunDetail, RunState, RunStep, WorkflowManifest, WorkflowEvents, WorkflowMap, WorkflowMapPart, WorkflowRun } from '../api/types'

const capitalize = (words: string) => words.charAt(0).toUpperCase() + words.slice(1)
export const uncapitalize = (words: string) => words.charAt(0).toLowerCase() + words.slice(1)

export function withoutGroup(name: string) {
  return name.replace(/^s\d\d[-_ ]+(?=.)/iu, '')
}

const services = new Map(['GitHub', 'GitLab', 'LinkedIn', 'YouTube'].map((name) => [name.toLowerCase(), name]))

export function workflowLabel(name: string): string {
  const words = withoutGroup(name)
    .replace(/GitHub|GitLab|LinkedIn|YouTube/gu, (word) => word[0] + word.slice(1).toLowerCase())
    .replace(/([a-z])([A-Z])/gu, (_, first, next) => `${first} ${next.toLowerCase()}`)
    .replaceAll(/[-_]/g, ' ')
    .replace(/\b(api|url|id|crm|vat|pdf|ai|sms|faq|seo|csv|iban|cv|hr)\b/giu, (word) => word.toUpperCase())
  return capitalize(words.split(' ').map((word) => services.get(word.toLowerCase()) ?? word).join(' '))
}

export function stepLabels(step: WorkflowManifest['steps'][number], manifest: WorkflowManifest) {
  const instruction = manifest.instructions?.find(one => one.name === step.instruction)
  const outputs = [...step.outputs ?? [], ...instruction?.outputs ?? []]
  const sources = [...manifest.inputs ?? [], ...manifest.steps.flatMap(one => one.outputs ?? [])]
  const names = step.ask?.map(name => sources.find(field => field.name === name)?.label || workflowLabel(name.split('.').at(-1)!))
    ?? outputs.map(field => field.label || workflowLabel(field.name))
  const labels = names.map(name => name.split(' ').length >= 3 ? '“' + name + '”' : /^[A-Z][A-Z]/u.test(name) ? name : uncapitalize(name))
  return new Intl.ListFormat('en-GB').format(labels.length > 3 ? [...labels.slice(0, 2), (labels.length - 2) + ' more'] : labels)
}

export function changeInputs(detail?: RunDetail, step?: string) {
  const condition = step && detail?.conditions?.[step]
  const names = new Set(condition?.match(/\bworkflow\.\w+/g))
  return Object.keys(detail?.inputs ?? {}).filter(name => names.has('workflow.' + name))
}

export function failureWords(failure?: string | null, reason?: string | null, total = 0) {
  const text = failure?.trim()
  if (reason === 'gate_timeout' || /question expired|gate timed out/i.test(text || ''))
    return { lead: 'Nobody answered the question in time.' }
  if (!text) return { lead: 'Druks did not record a reason.' }
  const items = text.split('\n').map(line =>
    /^\w+ '(.+?)': The step '[^']+' of the workflow '[^']+' .*?the workflow '[^']+'(?: failed)?: (.+)$/u.exec(line))
  if (total && items.length <= total && items.every(item => item !== null)) {
    const lines = items.map(item => item[1] + ': ' + item[2])
    return { lead: lines.length + ' of ' + total + ' did not finish.', lines, technical: text }
  }
  const revoked = /OAuth refresh for '([a-z0-9_-]+)' failed: .*?(?:revoked|sign in again)/iu.exec(text)
  if (revoked) return { lead: workflowLabel(revoked[1]!) + ' signed you out. Connect it again.', technical: text }
  if (/exited with (?:the )?code|exit status \d+/i.test(text))
    return { lead: 'A script stopped with an error.', technical: text }
  if (/no model|model is not configured/i.test(text))
    return { lead: 'No model is set up for the agent. An admin adds one in Settings → Providers.', technical: text }
  if (/workflow (?:was |has )?changed|manifest (?:was |has )?changed|met a changed step/i.test(text))
    return { lead: 'The workflow was changed while it was working.' }
  const output = text.match(/cannot (?:make|work out|render) (?:the )?(?:output |value )?['“]([^'”]+)['”]/i)
  if (output) return { lead: '“' + workflowLabel(output[1]!) + '” could not be worked out.', technical: text }
  const words: string[] = []
  const technical: string[] = []
  for (const line of text.split('\n')) {
    if (/Traceback |^\s*File "|\{\{|https?:\/\/\S{60}|\b[\w./:+-]{25,}|\w+Error:|^\s*at \w+\./.test(line)) technical.push(line)
    else if (line.trim()) words.push(line.trim())
  }
  const readable = words.join(' ') || 'Something went wrong.'
  const [lead, ...rest] = (readable[0]!.toUpperCase() + readable.slice(1) + (/[.!?]$/.test(readable) ? '' : '.')).split(/(?<=[.!?])\s+/)
  return { lead, rest: rest.join(' '), technical: technical.join('\n') }
}

export function workflowAgent(value: string, agents: AgentListEntry[]) {
  if (value.startsWith('{{')) {
    const [root, name] = value.slice(2, -2).trim().split('.')
    return `From ${root === 'record' ? 'field' : 'input'} '${name}'`
  }
  return agents.find((agent) => agent.slug === value)?.name ?? workflowLabel(value)
}

/** The start by one of ``events``, such as "When a pull request opens in GitHub". An event
 * with no label shows its name. */
export function eventWords(events: string[], labels: WorkflowEvents = {}, onPage = false): string {
  const words = events.map((event) => {
    const label = labels[event]?.label
    return label ? `when ${uncapitalize(label)}` : !onPage ? `on ${event}` : `when ${uncapitalize(workflowLabel(event.replaceAll('.', ' ')))}`
  })
  return capitalize(words.join(' or '))
}

export const workflowMapQuery = { queryKey: ['page', '', 'workflow-map'], queryFn: () => api.readWorkflowMap() }
export const workflowEventsQuery = { queryKey: ['workflowEvents'], queryFn: () => api.listWorkflowEvents() }

export const editPath = (file: string) => `/workflows/edit?file=${encodeURIComponent(file)}`
export const watcherPath = (name: string) => `/workflows/edit?watcher=${encodeURIComponent(name)}`

export function partPath(part: WorkflowMapPart) {
  switch (part.kind) {
    case 'Agent': return part.agentId ? `/agents/${part.agentId}` : '/agents'
    case 'Workflow': return part.problems ? editPath(part.file!) : `/workflows/${part.name}`
    case 'App': return part.problems ? editPath(part.file!) : part.file ? `/apps/${part.name}/settings/details` : appHome(part.name)
    case 'Step': return `/workflows/steps/${encodeURIComponent(part.name)}`
    case 'Service': return `/settings/connections?service=${encodeURIComponent(part.name)}`
    case 'Watcher': return part.file ? editPath(part.file) : watcherPath(part.name)
  }
}

export function changeReaches(parts: WorkflowMap, key: string) {
  const reached = new Set([key])
  for (const source of reached) {
    for (const [id, part] of Object.entries(parts)) {
      if (part.uses.includes(source)) reached.add(id)
    }
  }
  reached.delete(key)
  return [...reached].map((id) => parts[id]!)
}

/** What starts a workflow, in words. */
export function whenItStarts({ runs, record }: MappedWorkflow, events?: WorkflowEvents, onMap = false) {
  const changed = new Set(runs.onRecordChange?.map((change) => change.split('.')[0]!))
  const starts = []
  const noun = (name: string) => onMap ? uncapitalize(workflowLabel(name)) : workflowLabel(name)
  if (runs.onRecordAdd && record) {
    const isChanged = changed.delete(record)
    starts.push(`When a ${noun(record)} is ${isChanged ? 'added or changed' : 'added'}`)
  }
  for (const name of changed) starts.push(`When a ${noun(name)} changes`)
  // A schedule is a cron of five fields, or the name of the field that holds the time.
  if (runs.onSchedule?.includes(' ')) starts.push(onMap ? timetable(runs.onSchedule) : cronWords(runs.onSchedule))
  else if (runs.onSchedule) starts.push(onMap && record
    ? `At the ${noun(runs.onSchedule.split('.').at(-1)!.replace(/_(at|on)$/u, ''))} of each ${noun(record)}`
    : `At the time in ${runs.onSchedule}`)
  if (runs.onEvent) starts.push(eventWords(Object.keys(runs.onEvent), events, onMap))
  if (runs.onWorkflowFinished) starts.push(`After ${runs.onWorkflowFinished.map((name) => onMap ? `“${workflowLabel(name)}”` : workflowLabel(name)).join(', ')}`)
  const words = starts.join(' · ')
  if (!runs.onDemand) return words || 'Has no start'
  if (words) return `${words}, or from Start`
  if (record) return `From Start, on a ${uncapitalize(workflowLabel(record))}`
  return 'From Start'
}

export function liveWords(live: number) {
  return live === 1 ? '1 run goes on now' : `${live} runs go on now`
}

export const connectPath = (slug: string, name: string) =>
  `/api/oauth/${slug}/connect?next=${encodeURIComponent(`/workflows/${name}`)}`

export const isFailed = (run: WorkflowRun) => run.state === 'failed' || run.state === 'orphaned'

export const NOT_VALID = 'Not valid. Druks cannot start again until you fix this file.'

// Druks loads a file only when it starts, so a saved change waits for that start.
export const STATE_NOTES: Partial<Record<FileState, string>> = {
  new: 'Druks runs this workflow after its next start.',
  changed: 'Druks runs the change after its next start. That start cancels the live runs of this workflow.',
  removed: 'Druks stops this workflow at its next start. That start cancels its live runs.',
}

export const LOOKS: Record<RunState, [string, typeof CircleCheck, string]> = {
  finished: ['finished', CircleCheck, 'Finished'],
  running: ['running', CircleDot, 'Working'],
  scheduled: ['running', CircleDot, 'Working'],
  parked: ['waits', CircleHelp, 'Waits for an answer'],
  failed: ['failed', CircleX, 'Failed'],
  orphaned: ['none', CircleSlash, 'Stopped'],
  cancelled: ['none', CircleSlash, 'Stopped'],
}

export const STEP_LOOKS: Record<RunStep['state'], [string, typeof CircleCheck, string]> = {
  finished: LOOKS.finished,
  skipped: ['none', CircleMinus, 'Skipped'],
  running: LOOKS.running,
  waiting: LOOKS.parked,
  failed: LOOKS.failed,
  cancelled: LOOKS.cancelled,
  not_reached: ['none', Circle, 'Not reached'],
}

/** The examples of New workflow. Each names an agent; the editor puts in one that the person has. */
export const EXAMPLES = [
  {
    Icon: Play,
    title: 'Check blog post',
    text: 'You paste a draft. It checks the facts, then corrects the language.',
    file: `apiVersion: druks/v1
kind: Workflow
name: check-blog-post
description: Checks the facts of a draft, then corrects its language.
agent: technical-writer
runs:
  onDemand: true
inputs:
  - {name: draft, type: markdown}
instructions:
  - name: find_mistakes
    prompt: |
      List each wrong name, number and link in this draft,
      with a source: {{ workflow.draft }}
    outputs:
      - {name: mistakes, type: markdown}
  - name: correct
    prompt: |
      Correct these mistakes, then the grammar. Keep the voice of
      the writer. Mistakes: {{ workflow.mistakes }}
      Draft: {{ workflow.draft }}
    outputs:
      - {name: post, type: markdown}
steps:
  - {name: check_facts, instruction: find_mistakes}
  - {name: correct_text, instruction: correct}
outputs:
  - {name: post}
`,
  },
  {
    Icon: Clock,
    title: 'Watch our competitors',
    text: 'Every Monday, it reads their news and writes what changed.',
    file: `apiVersion: druks/v1
kind: Workflow
name: watch-our-competitors
description: Reads the news of our competitors and writes one page about what changed.
agent: sales-researcher
runs:
  onDemand: true
  onSchedule: "0 9 * * 1"
instructions:
  - name: list_changes
    prompt: |
      Read the news and the changelogs of Fabrikam, Contoso and
      Adventure Works. List what changed in the last seven days.
    outputs:
      - {name: changes, type: markdown}
  - name: write_page
    prompt: |
      Write one page from this list. Start with the change that
      matters most to us: {{ workflow.changes }}
    outputs:
      - {name: page, type: markdown}
steps:
  - {name: read_the_news, instruction: list_changes}
  - {name: write_one_page, instruction: write_page}
outputs:
  - {name: page}
`,
  },
  {
    Icon: Zap,
    title: 'Explain pull request',
    text: 'When one opens in GitHub, it posts a comment on what changes.',
    file: `apiVersion: druks/v1
kind: Workflow
name: explain-pull-request
description: Reads a new pull request and posts a comment that says what changes.
agent: technical-writer
runs:
  onEvent:
    github.pr_opened: {}
inputs:
  - {name: repo, type: repository}
  - {name: pr_number, label: Pull request, type: number}
instructions:
  - name: explain
    prompt: |
      Read pull request {{ workflow.pr_number }} of {{ workflow.repo }}.
      Say in plain words what changes, and what can break.
    outputs:
      - {name: summary, type: markdown}
  - name: comment
    prompt: |
      Post this text as a comment on pull request
      {{ workflow.pr_number }}: {{ workflow.summary }}
steps:
  - {name: read_the_change, instruction: explain}
  - {name: post_the_comment, instruction: comment}
outputs:
  - {name: summary}
`,
  },
  {
    Icon: CircleHelp,
    title: 'Reply to customer',
    text: 'It drafts the reply, then waits for your answer.',
    file: `apiVersion: druks/v1
kind: Workflow
name: reply-to-customer
description: Drafts the reply to a customer and asks you before it goes on.
agent: support-lead
runs:
  onDemand: true
inputs:
  - {name: message, type: markdown}
instructions:
  - name: draft
    prompt: |
      Draft a short reply to this customer: {{ workflow.message }}
      Ask what you need to know, such as a price or a date.
    outputs:
      - {name: reply, type: markdown}
      - {name: questions, type: text, many: true}
  - name: finish
    prompt: |
      Put these answers in the reply: {{ workflow.answers }}
      Reply: {{ workflow.reply }}
    outputs:
      - {name: final_reply, type: markdown}
steps:
  - {name: draft_the_reply, instruction: draft}
  - {name: ask_you, ask: [reply, questions]}
  - {name: finish_the_reply, instruction: finish}
outputs:
  - {name: final_reply}
`,
  },
]
