import { useEffect, useRef, useState } from 'react'

import { subjectApi } from '../api/client'
import type { RunSummary } from '../api/types'
import { AppPagesProvider } from '../druksui/AppPage'
import { GateControls } from '../druksui/GateControls'
import { useFormatters } from '../lib/preferences'
import { httpUrl, pageTime, relTimeFromIso, taskWords } from '../lib/format'
import { isActiveRun } from '../lib/states'
import { CancelRun, RetryRun } from './RunControls'
import { RunTranscript } from './RunTranscript'
import { StatusGlyph } from './StatusGlyph'
import { WatchBrowser } from './WatchBrowser'

export function RunBlock({
  run,
  newest,
  selected,
  expected,
  failureBelow,
  callBelow,
  pageStatus,
  onRetried,
}: {
  run: RunSummary
  newest: boolean
  selected: boolean
  expected?: string
  /** The page shows why the run failed below the block, at the step that failed. */
  failureBelow?: boolean
  /** The page shows the last agent call below the block, at the step that made it. */
  callBelow?: boolean
  pageStatus?: string
  onRetried?: (runId: string) => void
}) {
  const { timezone } = useFormatters()
  const ask = run.state === 'parked' ? run.inputRequest : null
  const call = run.agentCalls.at(-1)
  const task = taskWords(run)
  const [open, setOpen] = useState(false)
  const block = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (selected) {
      block.current?.focus({ preventScroll: true })
      block.current?.scrollIntoView({ block: 'start' })
    }
  }, [selected])
  return (
    <div
      className="subject-run mono"
      ref={block}
      tabIndex={-1}
      aria-label={pageStatus ? run.label : `${run.label} run ${run.id}`}
    >
      <div className="subject-run-head">
        <StatusGlyph state={run.state} />
        <span>{run.label}</span>
        <span className="dim">{pageStatus || run.state}</span>
        <span className="dim">{pageStatus ? pageTime(run.updatedAt, timezone) : relTimeFromIso(run.updatedAt)}</span>
        {run.agentCalls.map(agentCall => agentCall.status === 'running' && (
          <WatchBrowser key={agentCall.id} agentCallId={agentCall.id} />
        ))}
        {isActiveRun(run) && <CancelRun onPage={Boolean(pageStatus)} runId={run.id} />}
        {run.state === 'failed' && newest && <RetryRun onPage={Boolean(pageStatus)} runId={run.id} onRetried={onRetried} />}
      </div>
      {task && <p className="run-task" title={task}>{task}</p>}
      {ask?.presentation !== 'external' && (expected || ask?.presentation === 'in_app') && (
        <AppPagesProvider app={run.app}>
          <GateControls run={run.id} expected={expected} />
        </AppPagesProvider>
      )}
      {ask?.presentation === 'external' && (
        <div className="ins-needs">
          <div className="ins-needs-k">
            <span>◆</span> {pageStatus ? 'Question' : 'needs you'}
          </div>
          <div className="ins-needs-body">
            {ask.label ?? (pageStatus ? 'Open the question to see what it asks.' : 'This run needs your input.')}
            {httpUrl(ask.url) && (
              <>
                {' '}
                <a className="ins-link" href={httpUrl(ask.url)} target="_blank" rel="noreferrer">
                  {pageStatus ? 'Open' : 'Open request ↗'}
                </a>
              </>
            )}
          </div>
        </div>
      )}
      {run.state === 'failed' && run.failure && !failureBelow && (
        <div className="ins-fail">
          <div className="ins-fail-k">
            <span>✕</span> {pageStatus ? 'It did not finish' : 'failed'}
          </div>
          <div className="ins-fail-body">{run.failure}</div>
        </div>
      )}
      {call && !callBelow && (
        <button
          type="button"
          className="ins-run-link subject-run-more druks-button druks-button--quiet druks-button--compact"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
        >
          {open ? '▾' : '▸'} transcript
        </button>
      )}
      {open && call && (
        <RunTranscript
          basePath={subjectApi.transcriptBase(call.id)}
          isLive={call.status === 'running'}
        />
      )}
      {run.state === 'failed' && !call && !run.failure && (
        <div className="ins-fail-body dim">failed before any agent step</div>
      )}
    </div>
  )
}
