import { useQuery } from '@tanstack/react-query'
import { ArrowRight, Check, Download, Hash, Info, List, Pencil, Trash2, Bot, CircleDashed, CircleHelp, CircleSlash, Clock, Play, Plug, Puzzle, Terminal, Workflow, Zap } from 'lucide-react'
import { Link } from 'wouter'
import { useLocationProperty } from 'wouter/use-browser-location'

import { api } from '../api/client'
import type { RunState, Service, WorkflowEvents, WorkflowManifest, WorkflowRun } from '../api/types'
import { cronWords } from '../lib/cron'
import { cancelReason, eventWords, EXAMPLES, isFailed, stepLabels, LOOKS, uncapitalize, workflowEventsQuery, workflowLabel } from '../lib/workflows'

/** The icon and the word of the state of a run, and the reason of a stopped run.
 * ``question`` is the run that waits for the person. */
export function RunStateLabel({ run, question }: { run?: WorkflowRun; question?: string | null }) {
  const [look, Icon, word] = run ? LOOKS[run.state] : ['none', CircleDashed, 'No runs yet']
  const reason = cancelReason(run)
  return (
    <>
      <span className={`wf-state wf-state--${look}`}>
        <Icon size={16} aria-hidden="true" />{run && run.id === question ? 'Waits for your answer' : word}
      </span>
      {reason && <span className="wf-sub">{reason}</span>}
    </>
  )
}

const BARS: Partial<Record<RunState, string>> = {
  failed: 'bad', orphaned: 'bad', parked: 'wait', running: 'run', scheduled: 'run', cancelled: 'no',
}

/** The last 10 runs, oldest first. The height of a bar is how long its run took. */
export function RunBars({ runs }: { runs: WorkflowRun[] }) {
  const shown = runs.slice(0, 10).reverse()
  const duration = (run: WorkflowRun) => Math.max(1, Date.parse(run.updatedAt) - Date.parse(run.createdAt))
  const longest = Math.max(1, ...shown.map(duration))
  const finished = shown.filter((run) => run.state === 'finished').length
  return (
    <span className="wf-bars" role="img" aria-label={`Last ${shown.length} runs: ${finished} finished, ${shown.filter(isFailed).length} failed`}>
      {shown.map((run) => (
        <i key={run.id} className={BARS[run.state]} style={{ height: `${4 + (20 * duration(run)) / longest}px` }} />
      ))}
    </span>
  )
}

/** What starts the workflow, in words, and a second line when it also runs on a schedule. */
function startWords(manifest: WorkflowManifest, schedule: string | null, isPaused: boolean, labels?: WorkflowEvents) {
  const runs = manifest.runs ?? {}
  const events = Object.keys(runs.onEvent ?? {})
  if (runs.onDemand) {
    const also = schedule && (isPaused ? 'Its schedule is paused' : `Also ${uncapitalize(cronWords(schedule))}`)
    return { Icon: Play, first: 'On demand', also }
  }
  if (schedule) return { Icon: Clock, first: cronWords(schedule), also: isPaused ? 'Paused' : '' }
  if (events.length) return { Icon: Zap, first: eventWords(events, labels), also: '' }
  if (runs.onWorkflowFinished?.length)
    return { Icon: Workflow, first: `After ${runs.onWorkflowFinished.map(workflowLabel).join(', ')}`, also: '' }
  return { Icon: CircleSlash, first: 'Does not run', also: '' }
}

export function StartWhen({ manifest, schedule, isPaused, isAdmin }: { manifest: WorkflowManifest; schedule: string | null; isPaused: boolean; isAdmin: boolean }) {
  const labels = useQuery({ ...workflowEventsQuery, enabled: isAdmin && Boolean(manifest.runs?.onEvent) })
  const { Icon, first, also } = startWords(manifest, schedule, isPaused, labels.data)
  return (
    <span className="wf-with-icon">
      <Icon size={16} aria-hidden="true" />
      <span><span className="wf-line">{first}</span>{also && <span className="wf-sub">{also}</span>}</span>
    </span>
  )
}

function stepDescription(step: WorkflowManifest['steps'][number], manifest: WorkflowManifest, services: Service[]) {
  const labels = stepLabels(step, manifest)
  if (step.remove) return 'Removes the ' + workflowLabel(step.remove) + '.'
  if (step.fail) return 'Can stop here with a message.'
  if (step.uses) {
    const item = Object.keys(step.forEach ?? {})[0]
    const workflow = workflowLabel(step.uses)
    return item ? `Starts “${workflow}” for each ${workflowLabel(item)}.` : `Runs “${workflow}”.`
  }
  if (!labels) return 'Does its part.'
  if (step.ask) return `Asks you ${step.approves ? 'to approve' : 'about'} the ${labels}.`
  if (step.instruction) return `An agent writes the ${labels}.`
  if (step.run) return `A script works out the ${labels}.`
  if (step.call) {
    const [slug] = step.call.split('.')
    return `Gets the ${labels} from ${services.find(one => one.slug === slug)?.title ?? slug}.`
  }
  return `Fills in the ${labels}.`
}

/** Each step of the workflow: a script, an agent with its prompt, a question, a call of a service, a shared step, or another workflow. */
export function StepList({ manifest, stepFiles, onPage }: { onPage?: boolean; manifest: WorkflowManifest; stepFiles: string[] }) {
  const services = useQuery({ queryKey: ['services'], queryFn: api.services, enabled: Boolean(onPage) })
  const prompts = Object.fromEntries((manifest.instructions ?? []).map((one) => [one.name, one.prompt ?? '']))
  return (
    <ol className={onPage ? "wf-progress" : "wf-steps"}>
      {manifest.steps.map((step) => {
        if (onPage) {
          const Mark = step.ask ? step.approves ? Check : CircleHelp : step.uses ? ArrowRight : step.remove ? Trash2 :
            step.fail ? Info : step.instruction ? Pencil : step.call ? Download : step.run ? List : step.outputs?.length ? Hash : Info
          const technical = step.run?.trim().split('\n')[0] || (step.instruction && prompts[step.instruction]) || step.call
          return <li key={step.name}>
            <span className="dim"><Mark size={18} aria-hidden /></span>
            <div>
              <div className="wf-step-title"><strong>{workflowLabel(step.name)}</strong>{step.ask && <span className="dim">Question</span>}</div>
              <p>{stepDescription(step, manifest, services.data ?? [])}</p>
              {technical && <details><summary>Technical details</summary><pre>{technical}</pre></details>}
            </div>
          </li>
        }
        const [Icon, kind, text] = step.run
          ? [Terminal, 'Script', <code key="run">{step.run.trim().split('\n')[0]}</code>]
          : step.instruction
            ? [Bot, 'Agent', prompts[step.instruction]]
            : step.ask
              ? [CircleHelp, 'Question', 'Waits for your answer before it goes on.']
              : step.call
                ? [Plug, 'Service', <code key="call">{step.call}</code>]
                : !step.uses
                  ? [CircleSlash, 'Results', 'Gives the results in the file.']
                  : stepFiles.includes(step.uses)
                    ? [Puzzle, 'Shared step', `Runs ${workflowLabel(step.uses)}.`]
                    : [Workflow, 'Workflow', `Runs ${workflowLabel(step.uses)}.`]
        return (
          <li key={step.name}>
            <span className="wf-mark" aria-hidden="true"><Icon size={16} /></span>
            <div><strong>{workflowLabel(step.name)}</strong>
              <p>{text}</p>
            </div>
            <span className="wf-who">{kind}</span>
          </li>
        )
      })}
    </ol>
  )
}

/** The examples of a new workflow, each a link that opens the editor with its file. */
export function ExampleCards({ current, onSelect }: { current?: string, onSelect?: () => void }) {
  return (
    <div className="wf-examples">
      {EXAMPLES.map(({ Icon, title, text }) => (
        <Link key={title} onClick={onSelect} className="druks-choice-card" href={`/workflows/new?example=${encodeURIComponent(title)}`} aria-current={current === title || undefined}>
          <Icon aria-hidden="true" />
          <span className="druks-choice-card__title">{title}</span>
          <span className="druks-choice-card__text">{text}</span>
        </Link>
      ))}
    </div>
  )
}

/** After a save, the live runs that go on with the earlier version of the file. */
export function EarlierRuns() {
  const count: number = useLocationProperty(() => window.history.state?.earlierRuns ?? 0)
  return count > 0 && (
    <p className="wf-note" role="status">
      Saved. {count === 1 ? '1 run goes' : `${count} runs go`} on with the earlier version.
    </p>
  )
}
