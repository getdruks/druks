import { useState } from 'react'
import { ArrowDown, ArrowLeft, ArrowUp, Pencil, Trash2, X } from 'lucide-react'

import type { AgentListEntry, WorkflowEvents, WorkflowValue } from '../api/types'
import { cronWords } from '../lib/cron'
import {
  changeStart, fileName, insertItem, moveStep, removeStep, renameStep, renameValue, writeValue, type FilePath, type StartKind,
} from '../lib/workflowFile'
import { addIndex, canAsk, condition, possibleReaders, STEP_KINDS, valueField, type Panel, type Problem, type StepRow, type WorkflowSteps } from '../lib/workflowSteps'
import { eventWords, uncapitalize, workflowAgent, workflowLabel } from '../lib/workflows'
import { Button, Select, Textarea } from './Control'
import { CronField } from './CronField'
import { WorkflowPrompt } from './WorkflowPrompt'

interface PanelProps {
  text: string
  workflow: WorkflowSteps
  problems: Problem[]
  onEdit: (text: string, options?: { panel?: Panel, undo?: string, focusName?: boolean }) => void
  onYaml: () => void
}

function invalid(problems: Problem[], field: string) {
  return problems.some((problem) => problem.wrong && problem.field === field)
    ? { 'aria-invalid': true, 'aria-describedby': `wf-${field}-error` } : {}
}

function Errors({ problems, field }: { problems: Problem[], field: string }) {
  const errors = problems.filter((problem) => problem.wrong && problem.field === field)
  return errors.length ? <p className="wf-error" id={`wf-${field}-error`}>{errors.map((error) => error.message).join(' ')}</p> : null
}

function Kept({ keys, onYaml }: { keys: string[], onYaml: () => void }) {
  return keys.length ? <p className="wf-note">
    The file also has {[...new Set(keys)].join(', ')}. A change here keeps them.{' '}
    <button className="wf-quiet" onClick={onYaml}>Open the YAML</button>
  </p> : null
}

function extraKeys(item: object, shown: string[]) {
  return Object.keys(item).filter((key) => !shown.includes(key))
}

function Name({ name, label, placeholder = label, disabled, problems, field, onCommit }: {
  name?: string, label: string, placeholder?: string, disabled?: boolean, problems: Problem[], field: string, onCommit: (name: string) => void
}) {
  const [draft, setDraft] = useState<string | null>(null)
  const title = name ? workflowLabel(name) : ''
  return <input type="text" aria-label={label} disabled={disabled} {...invalid(problems, field)}
    placeholder={placeholder}
    value={draft ?? title} onChange={(event) => setDraft(event.target.value)}
    onKeyDown={(event) => { if (event.key === 'Enter') event.currentTarget.blur() }}
    onBlur={(event) => {
      if (event.target.value !== title) onCommit(event.target.value)
      setDraft(null)
    }} />
}

/** The type that the form shows. It shows a text and a longer text as one type. */
function shownType({ type, many }: WorkflowValue, isForm: boolean) {
  if (many) return type === 'text' ? 'list' : `list:${type}`
  if (type === 'text' && !isForm) return 'markdown'
  return type ?? 'inherited'
}

/** The results of the step ``giver``, or with no ``giver`` the fields of the form. */
function Values({ text, workflow, problems, onEdit, path, entries, giver }: PanelProps & {
  path: FilePath, entries: WorkflowValue[], giver?: number
}) {
  const isForm = giver === undefined
  const field = isForm ? 'inputs' : 'outputs'
  const { runs } = workflow.file
  // An agent answers with one long text at most.
  const hasLongText = path[0] === 'instructions' && entries.some((entry) => entry.type === 'markdown')
  const types = isForm ? { text: 'Text', number: 'Number', boolean: 'Yes or no', agent: 'Agent' }
    : { markdown: 'Text', list: 'List of texts', number: 'Number', boolean: 'Yes or no' }

  function add() {
    const name = fileName(`${isForm ? 'Field' : 'Value'} ${entries.length + 1}`, workflow.taken)!
    const type = isForm || hasLongText ? 'text' : 'markdown'
    const optional = isForm && (runs.onEvent || runs.onSchedule || runs.onWorkflowFinished)
    onEdit(insertItem(text, path, { name, type, ...(optional && { optional: true }) }))
  }

  return <fieldset {...invalid(problems, field)}>
    <legend className="druks-control-label">{isForm ? 'Form' : 'Results'}</legend>
    <div className="wf-values">
      {entries.map((entry, position) => {
        if (entry.value != null || entry.fields?.length || entry.choices?.length) return null
        const current = [...path, position]
        const label = workflowLabel(entry.name)
        const nameField = valueField(field, position, 'name')
        const typeField = valueField(field, position, 'type')
        const type = shownType(entry, isForm)
        return <div key={position} className="wf-value">
          <span className="druks-field"><Name name={entry.name} label={isForm ? 'Name of the field' : 'Name of the value'}
            problems={problems} field={nameField} onCommit={(words) => {
              const name = fileName(words, workflow.taken.filter((name) => name !== entry.name))
              const isShared = workflow.names.filter((name) => name === entry.name).length > 1
              const readers = isShared ? [] : possibleReaders(workflow, entry.name, giver)
              if (name) onEdit(renameValue(text, current, name, { giver, isShared }), readers.length
                ? { undo: `The name has changed. Look for “${entry.name}” in ${readers.join(', ')}.` } : {})
            }} /></span>
          <Select aria-label={`Type of ${label}`} value={type} {...invalid(problems, typeField)} onChange={(event) => {
            const choice = event.target.value
            const isShort = choice === 'list' || (choice === 'markdown' && hasLongText)
            const next = writeValue(text, [...current, 'type'], isShort ? 'text' : choice)
            onEdit(writeValue(next, [...current, 'many'], choice === 'list' ? true : null))
          }}>
            {!Object.hasOwn(types, type) && <option value={type}>{entry.many ? 'List of ' : ''}{workflowLabel(entry.type ?? 'inherited')}</option>}
            {Object.entries(types).map(([name, title]) => <option key={name} value={name}>{title}</option>)}
          </Select>
          <Button variant="quiet" size="compact" iconOnly aria-label={`Remove ${label}`} onClick={() => onEdit(writeValue(text, current, null))}>
            <X size={16} aria-hidden="true" />
          </Button>
          <Errors problems={problems} field={nameField} />
          <Errors problems={problems} field={typeField} />
        </div>
      })}
    </div>
    <button type="button" className="wf-quiet" onClick={add}>{isForm ? 'Add a field' : 'Add a result'}</button>
    <Errors problems={problems} field={field} />
  </fieldset>
}

function Setup({ text, workflow, agents, isSaved, problems, onEdit, onYaml }: PanelProps & { agents: AgentListEntry[], isSaved: boolean }) {
  const { file } = workflow
  const inputReads = file.inputs.filter((input) => input.type === 'agent' && !input.many)
    .map((input) => `{{ workflow.${input.name} }}`)
  const agentChoice = file.agent?.startsWith('{{') ? `{{ ${file.agent.slice(2, -2).trim()} }}` : file.agent
  const kept = extraKeys(file, ['apiVersion', 'kind', 'name', 'description', 'agent', 'runs', 'inputs', 'steps', 'instructions', 'outputs'])
  if (file.outputs.length) kept.push('outputs')
  if (file.instructions.some((item) => !file.steps.some((step) => step.instruction === item.name))) kept.push('instructions')
  return <>
    <label className="druks-field-group"><span className="druks-control-label">Name</span>
      <span className="druks-field"><Name name={file.name} label="Name" placeholder="Say what it does in three words or more" problems={problems} field="name" disabled={isSaved}
        onCommit={(words) => onEdit(writeValue(text, ['name'], fileName(words, [], '-')))} /></span>
      {isSaved && <span className="druks-field-help">The name stays, because its runs have it.</span>}
      <Errors problems={problems} field="name" />
    </label>
    <label className="druks-field-group"><span className="druks-control-label">Description</span>
      <Textarea aria-label="Description" value={file.description ?? ''} rows={3} {...invalid(problems, 'description')}
        onChange={(event) => onEdit(writeValue(text, ['description'], event.target.value || null))} />
      <Errors problems={problems} field="description" />
    </label>
    <label className="druks-field-group"><span className="druks-control-label">Agent</span>
      <Select aria-label="Agent" value={agentChoice ?? ''} {...invalid(problems, 'agent')}
        onChange={(event) => onEdit(writeValue(text, ['agent'], event.target.value || null))}>
        <option value="">No saved agent</option>
        {agentChoice && !inputReads.includes(agentChoice) && !agents.some((agent) => agent.slug === agentChoice) && <option value={agentChoice}>{workflowAgent(agentChoice, agents)}</option>}
        {inputReads.map((value) => <option key={value} value={value}>{workflowAgent(value, agents)}</option>)}
        {agents.filter((agent) => !agent.isPrivate || agent.slug === file.agent).map((agent) => <option key={agent.slug} value={agent.slug}>{agent.name}</option>)}
      </Select>
      <span className="druks-field-help">It does each Agent step, with its own instructions, skills and model.</span>
      <Errors problems={problems} field="agent" />
    </label>
    <Kept keys={kept} onYaml={onYaml} />
  </>
}

function Start(props: PanelProps & { events: WorkflowEvents, timezone?: string }) {
  const { text, workflow, events, problems, timezone, onEdit, onYaml } = props
  const { file, event, eventNames, previousNames, startKind, hasManyStarts, supplied, files } = workflow
  const { runs } = file
  // The file changes only with the event, so that a look at another service changes nothing.
  const [picked, setPicked] = useState<string | null>(null)
  const service = picked ?? event?.service
  const choices = Object.entries(events)
  const services = [...new Set(choices.map(([, item]) => item.service))]
  const workflows = files.filter((part) => part.kind === 'Workflow')
  const firstChoices = {
    onEvent: choices[0]?.[0], onSchedule: '0 9 * * 1', onDemand: true, onWorkflowFinished: workflows[0]?.name,
  }
  const entryKeys = Object.values(runs.onEvent ?? {}).flatMap((entry) => Object.keys(entry))
  const kept = [...extraKeys(runs, ['onEvent', 'onSchedule', 'onWorkflowFinished', 'onDemand']), ...entryKeys]
  if (runs.onDemand) kept.push(...file.inputs.flatMap((entry) => extraKeys(entry, ['name', 'type', 'many'])))
  else if (file.inputs.some((entry) => entry.type !== event?.signIn?.slug && !supplied.some((one) => one.name === entry.name))) kept.push('inputs')

  function change(key: StartKind, value: string | boolean) {
    setPicked(null)
    const next = key === 'onEvent' ? events[String(value)] : undefined
    const lost = key === 'onEvent' ? '' : entryKeys.join(', ')
    onEdit(changeStart(text, key, value, next), {
      undo: `The start has changed.${lost && ` The file no longer has ${lost}.`}`,
    })
  }

  if (hasManyStarts) return <>
    {eventNames.length > 0 && <span>{eventWords(eventNames, events)}</span>}
    {runs.onSchedule && <span>{cronWords(runs.onSchedule, timezone)}</span>}
    {previousNames.length > 0 && <span>After {previousNames.map(workflowLabel).join(' or ')}</span>}
    {runs.onDemand && <span>When somebody starts it</span>}
    <Kept keys={['more than one start', ...kept]} onYaml={onYaml} />
  </>
  return <>
    <label className="druks-field-group"><span className="druks-control-label">How it starts</span>
      <Select value={startKind ?? ''} aria-label="How it starts" {...invalid(problems, 'runs')} onChange={({ target }) => {
        const key = target.value as StartKind
        change(key, firstChoices[key]!)
      }}>
        {!startKind && <option value="" disabled>Does not run</option>}
        <option value="onEvent" disabled={!choices.length}>When something happens in a service</option>
        <option value="onSchedule">On a schedule</option>
        <option value="onDemand">When somebody starts it</option>
        <option value="onWorkflowFinished" disabled={!workflows.length}>After another workflow</option>
      </Select>
      <Errors problems={problems} field="runs" />
    </label>
    {startKind === 'onEvent' && <>
      <label className="druks-field-group"><span className="druks-control-label">Service</span>
        <Select aria-label="Service" value={service ?? ''} onChange={({ target }) => setPicked(target.value)}>
          {!service && <option value="" disabled>{eventNames[0]}</option>}
          {services.map((service) => <option key={service}>{service}</option>)}
        </Select>
      </label>
      <fieldset {...invalid(problems, 'onEvent')}>
        <legend className="druks-control-label">Event</legend>
        <div className="wf-events">
          {choices.filter(([, item]) => item.service === service).map(([key, item]) => {
            const label = item.label ?? key
            // The service shows above, so a choice leaves out an end " in X" or " to X", where X is
            // the title of the service or its first words, such as "Outlook" of "Outlook Mail".
            const words = item.service.split(' ')
            const end = words
              .flatMap((_, index) => [' in ', ' to '].map((word) => word + words.slice(0, index + 1).join(' ')))
              .find((each) => label.endsWith(each))
            return <label key={key}>
              <input type="radio" name="event" checked={key === eventNames[0]} onChange={() => change('onEvent', key)} />
              {end ? label.slice(0, -end.length) : label}
            </label>
          })}
        </div>
        {event && event.service === service && <p className="wf-note">
          {event.schedule ? `Druks checks ${uncapitalize(cronWords(event.schedule))}.` : `${event.service} tells Druks at once.`}
          {event.signIn && ` Each person turns the workflow on for their own ${event.service}, in Settings.`}
        </p>}
        <Errors problems={problems} field="onEvent" />
      </fieldset>
    </>}
    {startKind === 'onSchedule' && <div className="druks-field-group" {...invalid(problems, 'onSchedule')}>
      <span className="druks-control-label">Schedule</span>
      <CronField label="Schedule" value={runs.onSchedule!} disabled={false} {...invalid(problems, 'onSchedule')}
        onChange={(value) => onEdit(writeValue(text, ['runs', 'onSchedule'], value), { undo: 'The start has changed.' })} />
      {timezone && <p className="wf-note">It runs in {timezone}, the installation timezone.</p>}
      <Errors problems={problems} field="onSchedule" />
    </div>}
    {startKind === 'onWorkflowFinished' && <label className="druks-field-group"><span className="druks-control-label">Workflow</span>
      <Select aria-label="Workflow" value={previousNames[0]} {...invalid(problems, 'onWorkflowFinished')}
        onChange={({ target }) => change('onWorkflowFinished', target.value)}>
        {!workflows.some((part) => part.name === previousNames[0]) && <option value={previousNames[0]}>{workflowLabel(previousNames[0]!)}</option>}
        {workflows.map((part) => <option key={part.name} value={part.name}>{part.title}</option>)}
      </Select>
      <Errors problems={problems} field="onWorkflowFinished" />
    </label>}
    {supplied.length > 0 && (!picked || picked === event?.service) && <div>
      <span className="druks-control-label">Values for the steps</span>
      <div className="wf-insert">{supplied.map((entry) => <span className="wf-chip" key={entry.name}>{workflowLabel(entry.name)}</span>)}</div>
    </div>}
    {startKind && startKind !== 'onDemand' && !event?.signIn && <label className="wf-check">
      <input type="checkbox" checked={Boolean(runs.onDemand)} onChange={({ target }) =>
        onEdit(writeValue(text, ['runs', 'onDemand'], target.checked || null), { undo: 'The start has changed.' })} />
      Somebody can start it too
    </label>}
    {runs.onDemand && !event?.signIn && <Values {...props} entries={file.inputs} path={['inputs']} />}
    <Kept keys={kept} onYaml={onYaml} />
  </>
}

function Step({ row, ...props }: PanelProps & { row: StepRow }) {
  const { text, workflow, problems, onEdit, onYaml } = props
  const { step, instruction, instructionIndex, index, kind, prompt, known, used } = row
  const { event, files } = workflow
  const [isAccessOpen, setIsAccessOpen] = useState(false)
  const base = ['steps', index]
  const results = kind === 'agent' ? instruction?.outputs ?? [] : step.outputs ?? []
  const outputPath = kind === 'agent' ? ['instructions', instructionIndex, 'outputs'] : [...base, 'outputs']
  const otherUsers = workflow.steps.filter((other) => other !== row && other.step.instruction && other.step.instruction === step.instruction)
  const signIn = event?.signIn
  const accessLabels: Record<string, string> = signIn?.access.length
    ? Object.fromEntries(signIn.access.map((name) => [`${signIn.slug}.${name}`, workflowLabel(name)]))
    : signIn ? { [signIn.slug]: event.service } : {}
  const needs = step.needs ?? []
  const showsNeeds = needs.length < 2 && !needs[0]?.includes('.')
  const ask = step.ask ?? []
  const shown = [...new Set([...known.filter(canAsk).map((entry) => entry.name), ...ask])]
  const runsInBox = kind === 'agent' || kind === 'script'
  const kept = extraKeys(step, ['name', 'run', 'instruction', 'ask', 'uses', 'outputs', 'access', 'needs'])
  if (instruction) kept.push(...extraKeys(instruction, ['name', 'prompt', 'outputs']))
  if (!showsNeeds) kept.push('needs')
  if (step.access?.some((name) => !accessLabels[name])) kept.push('access')
  if (kind === 'values' || kind !== 'script' && step.outputs?.length) kept.push('outputs')
  if (runsInBox) kept.push(...results.flatMap((entry) => extraKeys(entry, ['name', 'type', 'many'])))

  function toggle(key: 'ask' | 'access', value: string) {
    const values = step[key] ?? []
    const position = values.indexOf(value)
    const path = [...base, key]
    if (position < 0) onEdit(insertItem(text, path, value))
    else if (values.length === 1 && key === 'access') onEdit(writeValue(text, path, null))
    else onEdit(writeValue(text, [...path, position], null))
  }

  return <>
    <Errors problems={problems} field="name" />
    <Errors problems={problems} field="step" />
    {kind === 'agent' && <>
      {otherUsers.length > 0 && <p className="wf-note">Also used by {otherUsers.map((other) => other.title).join(', ')}.</p>}
      <WorkflowPrompt key={step.instruction} value={prompt} names={known.map((entry) => entry.name)}
        error={problems.filter((problem) => problem.wrong && problem.field === 'prompt').map((item) => item.message).join(' ') || null}
        onChange={(value) => onEdit(instruction ? writeValue(text, ['instructions', instructionIndex, 'prompt'], value)
          : insertItem(text, ['instructions'], { name: step.instruction, prompt: value }))} />
    </>}
    {kind === 'script' && <label className="druks-field-group wf-script">
      <span className="druks-control-label">Script</span>
      <Textarea aria-label="Script" spellCheck={false} rows={5} value={step.run} {...invalid(problems, 'run')}
        onChange={(event) => onEdit(writeValue(text, [...base, 'run'], event.target.value))} />
      <Errors problems={problems} field="run" />
      <span className="druks-field-help">It reads the values of the steps above as JSON on stdin, and prints what it gives as one JSON object.</span>
    </label>}
    {kind === 'question' && <fieldset {...invalid(problems, 'ask')}>
      <legend className="druks-control-label">Shown with the question</legend>
      {shown.map((name) => <label key={name} className="wf-check">
        <input type="checkbox" checked={ask.includes(name)} onChange={() => toggle('ask', name)} {...invalid(problems, 'ask')} />
        {workflowLabel(name)}
      </label>)}
      <Errors problems={problems} field="ask" />
      <p className="wf-note">The workflow waits for Continue or Stop. Stop ends it.</p>
    </fieldset>}
    {kind === 'shared' && <label className="druks-field-group"><span className="druks-control-label">Step or workflow</span>
      <Select aria-label="Step or workflow" value={step.uses} {...invalid(problems, 'uses')}
        onChange={(event) => onEdit(writeValue(text, [...base, 'uses'], event.target.value))}>
        {!used && <option value={step.uses} disabled>{step.uses || 'Choose a file'}</option>}
        {files.map((part) => <option key={part.name} value={part.name}>{part.title}</option>)}
      </Select>
      {used && <span className="druks-field-help">Gives {used.outputs.map((entry) => workflowLabel(entry.name)).join(', ') || 'no values'}.</span>}
      <Errors problems={problems} field="uses" />
    </label>}
    {(kind === 'script' || instruction) && <Values {...props} entries={results} giver={index} path={outputPath} />}
    {signIn && (runsInBox || step.access) && <fieldset {...invalid(problems, 'access')}>
      <legend className="druks-control-label">{event.service} access</legend>
      <p className="wf-access">
        {step.access?.map((name) => accessLabels[name] ?? name).join(', ') || 'None'}
        {runsInBox && <button type="button" className="wf-quiet" aria-expanded={isAccessOpen} onClick={() => setIsAccessOpen(!isAccessOpen)}>
          {isAccessOpen ? 'Close' : 'Change'}
        </button>}
      </p>
      {isAccessOpen && Object.entries(accessLabels).map(([name, label]) => <label key={name} className="wf-check">
        <input type="checkbox" checked={step.access?.includes(name) ?? false} onChange={() => toggle('access', name)} {...invalid(problems, 'access')} />
        {label}
      </label>)}
      <Errors problems={problems} field="access" />
    </fieldset>}
    {showsNeeds && (known.length > 0 || needs.length > 0) && <label className="druks-field-group">
      <span className="druks-control-label">When it runs</span>
      <Select aria-label="When it runs" value={needs[0] ?? ''} {...invalid(problems, 'needs')} onChange={({ target }) =>
        onEdit(target.value && needs.length ? writeValue(text, [...base, 'needs', 0], target.value)
          : writeValue(text, [...base, 'needs'], target.value ? [target.value] : null))}>
        <option value="">Always</option>
        {needs[0] && !known.some((entry) => entry.name === needs[0]) && <option value={needs[0]}>{workflowLabel(needs[0])}</option>}
        {known.map((entry) => <option key={entry.name} value={entry.name}>{condition(entry)}</option>)}
      </Select>
      <Errors problems={problems} field="needs" />
    </label>}
    {problems.filter(({ field }) => !field.startsWith('outputs-') && ![
      'name', 'step', 'prompt', 'run', 'ask', 'uses', ...(runsInBox ? ['outputs'] : []),
      ...(showsNeeds ? ['needs'] : []), ...(signIn ? ['access'] : []),
    ].includes(field)).map((item) => <p key={item.message} className="wf-error">{item.message}</p>)}
    <Kept keys={kept} onYaml={onYaml} />
  </>
}

function AddStep({ text, workflow, index, onEdit }: PanelProps & { index: number }) {
  const { file, steps, files, taken } = workflow
  function add(kind: string) {
    const labels: Record<string, string> = {
      agent: 'Ask an agent', script: 'Run a script', question: 'Ask me first', shared: files[0]?.title ?? 'Shared step',
    }
    const name = fileName(labels[kind]!, [...taken, ...file.instructions.map((entry) => entry.name)])!
    let next = text
    let fields
    if (kind === 'agent') {
      const answer = fileName('Answer', taken)
      const outputs = [{ name: answer, type: 'markdown' }]
      next = insertItem(next, ['instructions'], { name, prompt: '', outputs })
      fields = { instruction: name }
    } else if (kind === 'script') fields = { run: '' }
    else if (kind === 'question') {
      const known = steps[index]?.known ?? workflow.finalValues
      fields = { ask: known.filter(canAsk).slice(-1).map((value) => value.name) }
    } else fields = { uses: files[0]?.name }
    onEdit(insertItem(next, ['steps'], { name, ...fields }, index), { panel: index, focusName: true })
  }

  return <div className="wf-choices">
    {Object.entries(STEP_KINDS).map(([kind, { Icon, label, help }]) => help && (
      <button key={kind} type="button" className="druks-choice-card" disabled={kind === 'shared' && !files.length} onClick={() => add(kind)}>
        <Icon size={20} aria-hidden="true" />
        <span className="druks-choice-card__title">{label}</span>
        <span className="druks-choice-card__text">{help}</span>
      </button>
    ))}
  </div>
}

export function WorkflowPanels({ panel, onBack, ...props }: PanelProps & {
  panel: Panel, isSaved: boolean, agents: AgentListEntry[], events: WorkflowEvents, timezone?: string, onBack: () => void
}) {
  const { workflow, text, onEdit, problems } = props
  const { steps, file } = workflow
  const row = typeof panel === 'number' ? steps[panel] : null
  const title = row?.title ?? (panel === 'setup' ? 'Setup' : panel === 'start' ? 'Start' : 'Add a step')
  const kind = row && STEP_KINDS[row.kind]
  function move(direction: -1 | 1) {
    onEdit(moveStep(text, row!.index, direction), { panel: row!.index + direction })
  }
  return <section className="druks-panel wf-panel" aria-label={title}>
    <header>
      <button type="button" className="druks-button druks-button--quiet druks-button--compact wf-back" aria-label="Back to the steps" onClick={onBack}>
        <ArrowLeft size={16} aria-hidden="true" /><span className="wf-phone-hide">Steps</span>
      </button>
      {row && kind ? <>
        <span className="wf-mark"><kind.Icon size={16} aria-hidden="true" /></span>
        <label className="wf-title">
          <Name name={row.step.name} label="Name of the step" problems={problems} field="name" onCommit={(words) => {
            const taken = [...workflow.taken, ...file.instructions.map((entry) => entry.name)].filter((name) => name !== row.step.name)
            onEdit(renameStep(text, row.index, fileName(words, taken)))
          }} />
          <Pencil size={14} aria-hidden="true" />
        </label>
        <span className="wf-kind">{kind.label}</span>
        <div>
          <Button size="compact" variant="quiet" iconOnly aria-label="Move up" disabled={!row.index} onClick={() => move(-1)}><ArrowUp size={16} /></Button>
          <Button size="compact" variant="quiet" iconOnly aria-label="Move down" disabled={row.index === steps.length - 1} onClick={() => move(1)}><ArrowDown size={16} /></Button>
          <Button size="compact" variant="quiet" iconOnly aria-label="Remove this step" onClick={() =>
            onEdit(removeStep(text, row.index), {
              panel: steps.length > 1 ? Math.min(row.index, steps.length - 2) : 'start', undo: `${row.title} is removed.`,
            })}><Trash2 size={16} /></Button>
        </div>
      </> : <h2>{title}</h2>}
    </header>
    {row ? <Step key={row.index} {...props} row={row} />
      : panel === 'setup' ? <Setup {...props} /> : panel === 'start' ? <Start {...props} />
      : <AddStep {...props} index={addIndex(panel)} />}
  </section>
}
