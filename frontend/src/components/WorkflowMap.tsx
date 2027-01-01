import { useQuery } from '@tanstack/react-query'
import { Bot, Package, Plug, Puzzle, Radar, Workflow } from 'lucide-react'
import { Fragment, useEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { Link } from 'wouter'

import type { WorkflowMap as Parts, WorkflowMapPart } from '../api/types'
import { changeReaches, liveWords, partPath, whenItStarts, workflowEventsQuery } from '../lib/workflows'
import { Button } from './Control'

const icons = { Agent: Bot, App: Package, Workflow, Service: Plug, Step: Puzzle, Watcher: Radar }
const lanes = [
  { title: 'Apps and workflows', left: 276, width: 294, kinds: ['App', 'Workflow'] },
  { title: 'Agents', left: 0, width: 186, kinds: ['Agent'] },
  { title: 'Shared steps', left: 660, width: 190, kinds: ['Step'] },
  { title: 'Services', left: 980, width: 176, kinds: ['Service'] },
  { title: 'Watchers', left: 0, width: 186, kinds: ['Watcher'] },
]

type Position = { left: number, top: number, width: number }

function pathBetween(a: Position, b: Position) {
  const [start, end] = a.left < b.left ? [a, b] : [b, a]
  const y = start.top + 24
  const to = end.top + 24
  const x = end.left
  if (a.left === b.left) return `M${x},${y} C${x - 36},${y} ${x - 36},${to} ${x},${to}`
  const right = start.left + start.width
  const turn = x === 980 ? 850 : right
  const middle = (turn + x) / 2
  return `M${right},${y} H${turn} C${middle},${y} ${middle},${to} ${x},${to}`
}

export function WorkflowMap({ parts, search }: { parts: Parts, search: string }) {
  const [picked, setPicked] = useState<string | null>(null)
  const button = useRef<HTMLButtonElement>(null)
  const card = useRef<HTMLElement>(null)
  const events = useQuery(workflowEventsQuery)
  const entries = Object.entries(parts)
  const invalid = entries.filter(([, part]) => part.problems)
  const idle = entries.filter(([, part]) => part.isIdle)
  const active = picked ? parts[picked] : undefined
  const reaches = picked ? changeReaches(parts, picked) : []
  const affected = new Set([picked, ...reaches.map((part) => `${part.kind}:${part.name}`)])
  const live = reaches.reduce((count, part) => {
    if (!part.workflows.length) return count + part.live
    return count + part.workflows.filter((workflow) => workflow.uses.some((key) => affected.has(key)))
      .reduce((total, workflow) => total + workflow.live, 0)
  }, active?.live ?? 0)
  const positions: Record<string, Position> = {}
  const headings = []
  let height = 0
  let agentsEnd = 0
  for (const lane of lanes) {
    const rows = entries.filter(([, part]) => lane.kinds.includes(part.kind))
    if (lane.title === 'Watchers' && !rows.length) continue
    const top = lane.title === 'Watchers' ? Math.max(agentsEnd, height - 31 - rows.length * 62) : 0
    headings.push(<span className="wf-lane" key={lane.title} style={{ left: lane.left, top }}>{lane.title}</span>)
    const ordered = rows.map(([key]) => {
      const users = entries.flatMap(([id, other]) => other.uses.includes(key) && positions[id] ? [positions[id].top] : [])
      const center = users.length ? (Math.min(...users) + Math.max(...users)) / 2 : top + 30
      return { key, center }
    }).sort((a, b) => a.center - b.center)
    let next = top + 30
    for (const { key, center } of ordered) {
      const row = Math.max(next, center)
      positions[key] = { top: row, left: lane.left, width: lane.width }
      next = row + 62
      height = Math.max(height, next)
    }
    if (lane.title === 'Agents') agentsEnd = next + 10
  }
  useEffect(() => {
    if (!picked) return
    const escape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        button.current?.focus()
        setPicked(null)
      }
    }
    window.addEventListener('keydown', escape)
    return () => window.removeEventListener('keydown', escape)
  }, [picked])
  useEffect(() => {
    // The card of a part near the bottom can open below the window.
    card.current?.scrollIntoView({ block: 'nearest' })
  }, [picked])

  const match = search.trim().toLowerCase()
  function subtitle(key: string, part: WorkflowMapPart) {
    if (part.problems) return 'Not valid. The next start fails'
    const users = entries.filter(([, other]) => other.uses.includes(key)).length
    switch (part.kind) {
      case 'Agent': return `Works on ${users}`
      case 'Watcher': return part.isIdle ? 'Starts nothing' : part.event
      case 'Service': return part.file ? 'Service file' : 'Service of Druks'
      case 'Step': return `Used by ${users}`
      case 'Workflow': return whenItStarts(part.workflows[0]!, events.data, true)
      case 'App': return part.file ? `App · ${part.workflows.length} workflow${part.workflows.length === 1 ? '' : 's'} inside` : 'App · Python package'
    }
  }

  return <>
    {(invalid.length > 0 || idle.length > 0) && (
      <p className="wf-map-alerts">
        {invalid.length > 0 && <Link href={partPath(invalid[0]![1])}>{invalid.length === 1 ? '1 file is' : `${invalid.length} files are`} not valid</Link>}
        {invalid.length > 0 && idle.length > 0 && ' · '}
        {idle.length > 0 && <Link href={partPath(idle[0]![1])}>{idle.length === 1 ? '1 watcher does' : `${idle.length} watchers do`} not run</Link>}
      </p>
    )}
    <div className="wf-map-scroll">
      <div className="wf-map" style={{ minHeight: height }}>
        {headings}
        <svg width="1156" height={height} aria-hidden="true">
          {entries.flatMap(([id, part]) => part.uses.map((key) => (
            <path key={`${id}/${key}`} d={pathBetween(positions[id]!, positions[key]!)}
              className={active ? picked === id || picked === key ? 'strong' : 'faint' : undefined} />
          )))}
        </svg>
        {Object.keys(positions).map((id) => {
          const part = parts[id]!
          const position = positions[id]!
          const Icon = icons[part.kind]
          const selected = id === picked
          const faded = (active && !selected && !active.uses.includes(id) && !part.uses.includes(picked!))
            || !`${part.title} ${part.name} ${part.description ?? ''}`.toLowerCase().includes(match)
          return <Fragment key={id}>
            <button type="button" className="wf-part" style={position} aria-pressed={selected}
              aria-describedby={selected ? 'map-selection' : undefined}
              ref={selected ? button : undefined} data-faded={faded || undefined}
              data-invalid={part.problems || undefined} data-idle={part.isIdle || undefined}
              onClick={() => setPicked(id)}>
              <Icon size={15} aria-hidden="true" />
              <span><strong className="wf-line">{part.title}</strong><span className="wf-line">{subtitle(id, part)}</span></span>
            </button>
            {selected && (
              <section id="map-selection" className="wf-pick druks-panel" aria-label={part.title} aria-live="polite" ref={card}
                style={{ marginLeft: Math.min(position.left, 870), marginTop: position.top + 56 }}>
                <header><strong>{part.title}</strong>{part.kind === 'Step' ? 'Shared step' : part.kind}</header>
                <p className="wf-note"><ReactMarkdown allowedElements={[]} unwrapDisallowed>{part.description}</ReactMarkdown></p>
                {part.uses.length > 0 && <p className="wf-hidden">Uses {part.uses.map((key) => parts[key]!.title).join(', ')}.</p>}
                <p>A change reaches {reaches.length}{reaches.length > 0 && `: ${new Intl.ListFormat('en-GB').format(reaches.map((one) => one.title))}`}. <span className="wf-now">{liveWords(live)}.</span></p>
                <div>
                  <Link className="druks-button druks-button--compact druks-button--primary" href={partPath(part)}>Open</Link>
                  <Button size="compact" onClick={() => { button.current?.focus(); setPicked(null) }}>Close</Button>
                </div>
              </section>
            )}
          </Fragment>
        })}
      </div>
    </div>
  </>
}
