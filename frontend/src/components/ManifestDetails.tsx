import { useQuery } from '@tanstack/react-query'
import { CircleCheck, CircleX, Package, Plug, Puzzle, Table2, TriangleAlert, Workflow } from 'lucide-react'
import { useState } from 'react'
import { Link } from 'wouter'

import { api } from '../api/client'
import type { WorkflowMap, WorkflowMapPart } from '../api/types'
import { initials, relativeTimeInWords, relTimeFromIso, secondsSince } from '../lib/format'
import { changeReaches, KEEPS_VERSION, liveWords, partPath, whenItStarts, workflowEventsQuery, workflowLabel } from '../lib/workflows'
import { EarlierRuns } from './WorkflowParts'
import '../workflows.css'

export function FileText({ text }: { text: string }) {
  return <div className="wf-code">
    {text.replace(/\n$/, '').split('\n').map((line, index) => (
      <div key={index}><span aria-hidden="true">{index + 1}</span><span>{line.split(/(\b[\w-]+(?=: ))/g).map((token, tokenIndex) =>
        tokenIndex % 2 ? <span className="k" key={tokenIndex}>{token}</span> : token,
      )}</span></div>
    ))}
  </div>
}

/** What a Step file or an App file takes, gives and uses, what uses it, and its text. */
export function ManifestDetails({ part, parts }: { part: WorkflowMapPart, parts: WorkflowMap }) {
  const isApp = part.kind === 'App'
  const [isExpanded, setIsExpanded] = useState(!isApp)
  const file = useQuery({
    queryKey: ['page', '', 'workflow-text', part.file],
    queryFn: () => api.readWorkflowFile(part.file!),
  })
  const events = useQuery({ ...workflowEventsQuery, enabled: isApp })
  const key = `${part.kind}:${part.name}`
  const users = Object.values(parts).filter((other) => other.uses.includes(key))
  const reaches = changeReaches(parts, key)
  const uses = part.uses.map((id) => parts[id]!)
  const agents = uses.filter((one) => one.kind === 'Agent')
  const sources = uses.filter((one) => ['Service', 'Step', 'Workflow'].includes(one.kind))
  // The page of an app shows one note about the sign-ins for the whole list.
  const hasOnlySignIns = isApp && sources.length > 0 && sources.every((one) => one.hasSignIn)
  const live = users.flatMap((user) => user.workflows).filter((workflow) => workflow.uses.includes(key))
    .reduce((count, workflow) => count + workflow.live, 0)
  const records = Object.entries(part.records)
  let changed
  if (file.data) {
    if (isApp) changed = relativeTimeInWords(secondsSince(file.data.changedAt))
    else changed = relTimeFromIso(file.data.changedAt)
  }
  const lines = file.data?.text.trimEnd().split('\n').length
  return <div className="wf-columns">
    <aside>
      <EarlierRuns />
      <section className="druks-panel wf-card">
        <h2>Setup</h2>
        <dl className="wf-setup">
          {!isApp && <>
            <div><dt>Takes</dt><dd>{part.inputs.map((entry) => entry.name).join(', ') || 'None'}</dd></div>
            <div><dt>Gives</dt><dd>{part.outputs.map((entry) => entry.name).join(', ') || 'None'}</dd></div>
          </>}
          {agents.length > 0 && <div><dt>Agent</dt><dd>{agents.map((agent) => (
            <Link key={agent.name} href={partPath(agent)} className="wf-person">
              <span className="druks-avatar druks-avatar--small" aria-hidden="true">{initials(agent.title)}</span>{agent.title}
            </Link>
          ))}</dd></div>}
          <div><dt>Uses</dt><dd>{sources.length ? sources.map((one) => {
            const Icon = one.kind === 'Service' ? Plug : one.kind === 'Step' ? Puzzle : Workflow
            return <span key={`${one.kind}:${one.name}`}>
              <Link className="wf-with-icon" href={partPath(one)}>{!isApp && <Icon size={16} aria-hidden="true" />}{one.title}</Link>
              {!hasOnlySignIns && (one.hasSignIn ? <small>With the sign-in of each person</small> : one.isConnected && <small>The key is saved</small>)}
            </span>
          }) : 'None'}{hasOnlySignIns && <small>With the sign-in of each person</small>}</dd></div>
          <div><dt>File</dt><dd><code>{part.file}</code>{changed && <small>{isApp ? `${lines} lines · changed` : 'Changed'} {changed}</small>}</dd></div>
        </dl>
      </section>
      {isApp ? (
        <div className="druks-callout druks-callout--info wf-impact" role="note">
          <Table2 aria-hidden="true" /><div><strong>A record is a table</strong>
            <p>After you install a change of the file, run <code>druks init-db</code>. A new field adds a column. A field that you remove keeps its column and its data. Druks refuses a change of type. Restart Druks to use the file.</p>
          </div>
        </div>
      ) : reaches.length > 0 && (
        <div className="druks-callout druks-callout--warning wf-impact" role="note">
          <TriangleAlert aria-hidden="true" /><div><strong>A change reaches {reaches.length === 1 ? reaches[0]!.title : `all ${reaches.length}`}</strong>
            <p>Each new run uses the change. {KEEPS_VERSION} {live > 0 && <span className="wf-now">{liveWords(live)}.</span>}</p>
          </div>
        </div>
      )}
    </aside>
    <div>
      <section className="druks-panel wf-card">
        <h2>{isApp ? 'Workflows inside' : 'Used by'} <small>{isApp ? part.workflows.length : users.length}</small></h2>
        <ul className={isApp ? 'wf-runs' : 'wf-runs wf-users'}>
          {isApp ? part.workflows.map((workflow) => (
            <li key={workflow.name}>
              <div><span className="wf-line">{workflowLabel(workflow.name)}</span><span className="wf-sub">{whenItStarts(workflow, events.data)}</span></div>
            </li>
          )) : users.map((user) => {
            const Icon = user.kind === 'App' ? Package : Workflow
            const callers = user.workflows.filter((one) => one.uses.includes(key))
            const callerRuns = callers.reduce((total, one) => total + one.live, 0)
            return <li key={user.name}>
              <Icon size={16} aria-hidden="true" />
              <div>
                <Link href={partPath(user)}>{user.title}</Link>
                {callers.map((one) => <span className="wf-sub" key={one.name}>
                  In its {user.kind === 'App' && <>workflow <code>{one.name}</code>, </>}step <code>{Object.keys(one.steps).filter((step) => one.steps[step] === key).join(', ')}</code>
                </span>)}
              </div>
              {callerRuns > 0 && <span className="wf-at wf-now">{liveWords(callerRuns)}</span>}
            </li>
          })}
        </ul>
      </section>
      {isApp && <section className="druks-panel wf-card">
        <h2>Records <small>{records.length}</small></h2>
        <ul className="wf-runs">
          {records.map(([name, fields]) => <li key={name}>
            <div><span className="wf-line">{workflowLabel(name)}</span><span className="wf-sub">{fields.join(', ')}</span></div>
            <span className="wf-at">{fields.length} {fields.length === 1 ? 'field' : 'fields'}</span>
          </li>)}
        </ul>
      </section>}
      {file.isError && <p role="alert">{file.error.message}</p>}
      <div className="wf-file">
        <div className="wf-file-head">
          <code>{part.file}</code>
          {isApp ? <button className="wf-quiet" aria-expanded={isExpanded} onClick={() => setIsExpanded(!isExpanded)}>{isExpanded ? 'Hide the file' : 'Show the file'}</button>
            : part.problems ? <span className="wf-valid wf-bad"><CircleX size={16} />Not valid</span>
            : <span className="wf-valid"><CircleCheck size={16} />Valid</span>}
        </div>
        {isExpanded && file.data && <FileText text={file.data.text} />}
      </div>
    </div>
  </div>
}
