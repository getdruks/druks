import { Fragment } from 'react'
import { CircleSlash, Clock, FileText, Play, Plus, Workflow, Zap } from 'lucide-react'

import type { AgentListEntry, WorkflowEvents } from '../api/types'
import { cronWords } from '../lib/cron'
import { VALUE_TEMPLATE } from '../lib/workflowFile'
import { condition, firstSentence, STEP_KINDS, type Panel, type Problem, type StepRow, type WorkflowSteps } from '../lib/workflowSteps'
import { eventWords, uncapitalize, workflowAgent, workflowLabel } from '../lib/workflows'

function summary({ step, kind, prompt, used }: StepRow) {
  switch (kind) {
    case 'agent': return prompt.replace(VALUE_TEMPLATE, (_, name) => workflowLabel(name))
    case 'script': return step.run?.split('\n')[0]
    case 'question': return `Shows ${step.ask!.map(workflowLabel).join(' and ')}, then waits for your answer.`
    case 'shared': return used ? `Runs ${used.title}.` : step.uses
    case 'call': return step.call
    case 'values': return step.outputs?.map((entry) => workflowLabel(entry.name)).join(', ')
  }
}

const START_ICONS = { onEvent: Zap, onSchedule: Clock, onWorkflowFinished: Workflow, onDemand: Play }

function startDetail({ file, event, previousNames, startKind }: WorkflowSteps) {
  if (event?.signIn) return `On each ${event.service} sign-in that turns it on`
  if (event && !event.schedule) return `${event.service} tells Druks at once`
  if (previousNames.length) return 'When that workflow finishes'
  if (startKind !== 'onDemand') return null
  return `The person fills in ${file.inputs.map((input) => workflowLabel(input.name)).join(', ') || 'nothing'}`
}

export function WorkflowStepList({ workflow, agents, events, panel, problems, timezone, onOpen }: {
  workflow: WorkflowSteps, agents: AgentListEntry[], events: WorkflowEvents, panel: Panel, problems: Problem[], timezone?: string, onOpen: (panel: Panel) => void
}) {
  const { file, steps, eventNames, previousNames, startKind } = workflow
  const { runs } = file
  let setup = 'Name, description and agent'
  if (file.agent) {
    const agent = workflowAgent(file.agent, agents)
    setup = file.agent.startsWith('{{') ? `Agent ${uncapitalize(agent)}` : `${agent} does the agent steps`
  }
  const starts = [
    ...(eventNames.length ? [eventWords(eventNames, events)] : []),
    ...(runs.onSchedule !== undefined ? [cronWords(runs.onSchedule, timezone)] : []),
    ...previousNames.map((name) => `After ${workflowLabel(name)}`),
    ...(runs.onDemand ? ['When somebody starts it'] : []),
  ]

  function row(id: Panel, Mark: typeof FileText, title: string, text?: string | null, when?: string) {
    const problem = problems.find((item) => item.panel === id)
    return <button type="button" className="wf-row" id={`wf-row-${id}`} aria-current={panel === id ? 'step' : undefined} onClick={() => onOpen(id)}>
      <span className={`wf-mark${problem?.wrong ? ' wf-mark--failed' : ''}`}><Mark size={16} aria-hidden="true" /></span>
      <span>
        <strong>{title}</strong>
        <span className={problem?.wrong ? 'wf-bad' : 'wf-sub'}>{problem ? firstSentence(problem.message) : text}</span>
        {!problem && when && <span className="wf-if">{when}</span>}
      </span>
    </button>
  }

  function add(index: number, before?: string) {
    const id = `add-${index}` as const
    return <div className={before ? 'wf-join' : 'wf-join wf-join--last'}>
      <button type="button" className="wf-plus" id={`wf-row-${id}`} aria-expanded={panel === id}
        aria-label={before ? `Add a step before ${before}` : undefined} onClick={() => onOpen(id)}>
        <i><Plus size={13} strokeWidth={2.5} aria-hidden="true" /></i>{!before && 'Add a step'}
      </button>
    </div>
  }

  return <section className="druks-panel wf-list" aria-label="Steps">
    {row('setup', FileText, 'Setup', setup)}
    <div className="wf-rule" />
    {row('start', startKind ? START_ICONS[startKind] : CircleSlash, starts.join(' · ') || 'Does not run', startDetail(workflow))}
    {steps.map((item) => {
      const need = item.known.find((value) => value.name === item.step.needs?.[0])
      return <Fragment key={item.index}>
        {add(item.index, item.title)}
        {row(item.index, STEP_KINDS[item.kind].Icon, item.title, summary(item), need && condition(need))}
      </Fragment>
    })}
    {add(steps.length)}
  </section>
}
