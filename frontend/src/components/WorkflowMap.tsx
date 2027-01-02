import { useQuery } from '@tanstack/react-query'
import { Bot, ChevronRight, Eye, Package, Plug, Puzzle, Workflow, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { Link } from 'wouter'

import type { WorkflowMap as Parts, WorkflowMapPart as Part, WorkflowValue } from '../api/types'
import { EmptyPanel, PAGE_MARKS } from '../druksui/Blocks'
import { cronWords } from '../lib/cron'
import { changeReaches, KEEPS_VERSION, partPath, whenItStarts, workflowEventsQuery, workflowLabel } from '../lib/workflows'
import { AppGlyph } from './AppGlyph'
import { SearchField } from './SearchField'
import './WorkflowMap.css'

const icons = { Agent: Bot, App: Package, Workflow, Service: Plug, Step: Puzzle, Watcher: Eye }
const sections = { App: 'Apps', Workflow: 'Workflows', Agent: 'Agents', Step: 'Shared steps', Service: 'Services', Watcher: 'Watchers' }
const kinds = Object.keys(sections) as Part['kind'][]

function icon(part: Part) {
  const Icon = part.kind === 'App' ? PAGE_MARKS[part.icon ?? ''] : icons[part.kind]
  return Icon ? <Icon size={16} aria-hidden /> : <AppGlyph name={part.icon ?? 'box'} size={16} />
}

function problem(part: Part) {
  if (part.problems) return 'Not valid'
  if (part.kind === 'Service' && !part.isConnected) return 'Not connected'
  if (part.isPaused) return 'Does not run'
  return part.isIdle ? 'Starts nothing' : ''
}

function fields(values: WorkflowValue[]): string {
  return values.map(value => {
    const type = value.choices?.map(workflowLabel).join(' or ') || (value.type && workflowLabel(value.type))
    const details = [type, value.many && 'many', value.optional && 'optional', value.fields && fields(value.fields)]
    return [value.label || workflowLabel(value.name), ...details].filter(Boolean).join(' · ')
  }).join(', ')
}

export function WorkflowMap({ parts }: { parts: Parts }) {
  const [picked, setPicked] = useState('')
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState<'invalid' | 'idle' | ''>('')
  const button = useRef<HTMLButtonElement>(null)
  const card = useRef<HTMLElement>(null)
  const events = useQuery(workflowEventsQuery)
  const entries = Object.entries(parts).sort(([, a], [, b]) => a.title.localeCompare(b.title))
  const invalid = entries.filter(([, part]) => part.problems)
  const idle = entries.filter(([, part]) => part.isIdle || part.isPaused)
  const active = parts[picked]
  // A part can leave the map while its card is open. It does not open again by itself.
  if (picked && !active) setPicked('')
  const reached = new Set(active ? changeReaches(parts, picked) : [])
  const affected = entries.filter(([, part]) => reached.has(part))
  const live = affected.reduce((count, [, part]) => {
    if (!part.workflows.length) return count + part.live
    return count + part.workflows.filter(workflow => workflow.uses.some(id => id === picked || reached.has(parts[id]!)))
      .reduce((total, workflow) => total + workflow.live, 0)
  }, active?.live ?? 0)
  const workflows = entries.flatMap(([, part]) => part.workflows)
  function close() {
    button.current?.focus()
    setPicked('')
  }
  useEffect(() => {
    if (!picked) return
    card.current?.focus()
    const escape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') close()
    }
    window.addEventListener('keydown', escape)
    return () => window.removeEventListener('keydown', escape)
  }, [picked])

  if (!entries.length) return <EmptyPanel title="Nothing is on the map yet"
    description="Apps, workflows, agents and services show here once they are added." />

  function subtitle(id: string, part: Part) {
    const count = workflows.filter(one => one.uses.includes(id)).length
    const n = part.workflows.length
    const issue = problem(part)
    let line = ''
    switch (part.kind) {
      case 'App':
        line = n ? n + (n === 1 ? ' workflow' : ' workflows') : part.file ? 'App file' : 'Python package'
        break
      case 'Agent':
        line = part.chosenBy ? 'Chosen at each start of ' + part.chosenBy : count ?
          'Works on ' + count + (count === 1 ? ' workflow' : ' workflows') : 'Not used'
        break
      case 'Step':
        line = count ? 'Used by ' + count + (count === 1 ? ' workflow' : ' workflows') : 'Not used'
        break
      case 'Service':
        line = part.file ? 'Service file' : 'Service of Druks'
        break
      case 'Watcher': {
        const event = part.event && events.data?.[part.event]
        const name = part.event && workflowLabel(part.event.replaceAll('.', ' '))
        line = [part.schedule && cronWords(part.schedule, part.timezone ?? 'UTC'),
          event ? event.service + ': ' + (event.label || name) : name].filter(Boolean).join(' · ')
        break
      }
      case 'Workflow':
        if (part.workflows[0]) line = whenItStarts(part.workflows[0], events.data,
          workflows.some(one => Object.values(one.steps).includes(id)))
        break
    }
    return [line, issue].filter(Boolean).join(' · ')
  }

  function node(id: string, part: Part, chip = false) {
    const bad = problem(part)
    return <button key={id} type="button" className={chip ? 'wf-map-chip' : 'wf-part'}
      aria-pressed={id === picked} data-bad={!!bad || undefined} data-reached={reached.has(part) || undefined}
      onClick={event => {
        if (!card.current?.contains(event.currentTarget)) button.current = event.currentTarget
        setPicked(id)
      }}>
      {icon(part)}
      {chip ? <span>{part.title}{bad && ' · ' + (part.isIdle && !part.problems ? 'does not run' : bad.toLowerCase())}</span> : <>
        <span><strong>{part.title}</strong> <small>{subtitle(id, part)}</small></span>
        <ChevronRight size={16} aria-hidden />
      </>}
    </button>
  }

  function links(part: Part) {
    if (part.kind !== 'App' && part.kind !== 'Workflow') return null
    const uses = new Set([part])
    for (const source of uses) {
      for (const id of source.uses) {
        const other = parts[id]!
        // A workflow named in onWorkflowFinished starts this one, in the opposite direction.
        if (other.kind === 'Workflow' && source.workflows.some(one => one.runs.onWorkflowFinished?.includes(other.name))
          && !source.workflows.some(one => Object.values(one.steps).includes(id))) continue
        uses.add(other)
      }
    }
    const groups = kinds.slice(1).map(kind => {
      const links = entries.filter(([, other]) => other !== part && other.kind === kind && uses.has(other))
      if (!links.length) return null
      return <div key={kind}>
        <dt>{kind === 'Workflow' ? 'Starts' : sections[kind]}</dt>
        <dd>{links.map(([id, other]) => node(id, other, true))}</dd>
      </div>
    })
    if (part.kind === 'App' && part.workflows.length) groups.splice(1, 0,
      <div key="own"><dt>Workflows</dt><dd>{part.workflows.map(workflow =>
        <details key={workflow.name}>
          <summary className="wf-map-chip"><Workflow size={16} aria-hidden />{workflow.label || workflowLabel(workflow.name)}</summary>
          <small>{whenItStarts(workflow, events.data)}</small>
        </details>)}</dd></div>)
    return groups.some(Boolean) && <dl className="wf-map-links">{groups}</dl>
  }

  function section(title: string, rows: typeof entries) {
    if (!rows.length) return null
    const loose = []
    const cards = []
    for (const [id, part] of rows) {
      const groups = links(part)
      if (groups) cards.push(<div key={id} className="wf-map-row">{node(id, part)}{groups}</div>)
      else loose.push(node(id, part))
    }
    return <section className="dui-section" key={title}>
      <h2 className="dui-section-title">{title}</h2>
      <div className="wf-map-group">
        {cards}
        {!!loose.length && <div className="wf-map-loose">{loose}</div>}
      </div>
    </section>
  }

  const words = search.trim()
  const matching = filter === 'invalid' ? invalid : filter === 'idle' ? idle : entries.filter(([, part]) =>
    [part.title, part.name, part.description, part.event, ...part.workflows.map(one => one.label || one.name)]
      .join(' ').toLowerCase().includes(words.toLowerCase()))
  const others = filter || words ? entries.filter(entry => !matching.includes(entry)) : entries
  const rest = kinds.map(kind => section(sections[kind], others.filter(([, part]) => part.kind === kind)))
  function show(value: typeof filter, text = '') {
    setFilter(value)
    setSearch(text)
    setPicked('')
  }
  return <>
    {!!(invalid.length || idle.length) && <div className="wf-map-alerts">
      {!!invalid.length && <span>{invalid.length === 1 ? '1 file is not valid. Its next start fails.' :
        invalid.length + ' files are not valid. Their next start fails.'} <button className="druks-action-link" onClick={() => show('invalid')}>Show</button></span>}
      {!!idle.length && <span>{idle.length === 1 ? '1 watcher does' : idle.length + ' watchers do'} not run. <button className="druks-action-link" onClick={() => show('idle')}>Show</button></span>}
    </div>}
    <div className="dui-filters">
      <SearchField label="Search the map" value={search} onChange={value => show('', value)} />
      {(filter || words) && <>
        <span role="status">{matching.length ? matching.length + ' of ' + entries.length + ' match' : 'Nothing matches'}{words && ' “' + words + '”'}.</span>
        <button className="druks-action-link" onClick={() => show('')}>Show all</button>
      </>}
    </div>
    {active && <section className="wf-pick" key={picked} aria-label={active.title} tabIndex={-1} ref={card}>
      <header>
        <div><h2 className="dui-section-title">{active.title}</h2><small>{active.kind === 'Step' ? 'Shared step' : active.kind}</small></div>
        <button className="druks-button druks-button--quiet druks-button--icon-only" aria-label="Close" onClick={close}><X /></button>
      </header>
      <p data-bad={!!problem(active) || undefined}>{subtitle(picked, active)}</p>
      {!!active.reasons?.length && <details><summary>Technical details</summary>{active.reasons.map((why, i) => <p key={i}>{why}</p>)}</details>}
      {active.description && <p><ReactMarkdown allowedElements={[]} unwrapDisallowed>{active.description}</ReactMarkdown></p>}
      <p>A change to it reaches {affected.length || 'nothing else'}.</p>
      {kinds.map(kind => {
        const users = affected.filter(([, part]) => part.kind === kind)
        return !!users.length && <div key={kind}><h3>{sections[kind]} {users.length}</h3>
          <div className="wf-map-chips">{users.map(([id, part]) => node(id, part, true))}</div></div>
      })}
      {live > 0 && <p className="wf-now">{live === 1 ? '1 task is' : live + ' tasks are'} running now.</p>}
      {!!(affected.length || live) && <p>Each new run uses the change. {KEEPS_VERSION}</p>}
      {!!active.uses.length && <div><h3>Uses</h3><div className="wf-map-chips">{active.uses.map(id => node(id, parts[id]!, true))}</div></div>}
      {!!active.inputs.length && <p>Inputs · {fields(active.inputs)}</p>}
      {!!active.outputs.length && <p>Outputs · {fields(active.outputs)}</p>}
      {Object.entries(active.records).map(([name, names]) => <p key={name}>{[name, ...names].map(workflowLabel).join(' · ')}</p>)}
      <Link className="druks-button druks-button--compact" href={partPath(active)}>Open</Link>
    </section>}
    {filter || words ? <>
      {section('Matches', matching)}
      {!!others.length && <details key={filter + words}><summary>Show the other {others.length}</summary>{rest}</details>}
    </> : rest}
  </>
}
