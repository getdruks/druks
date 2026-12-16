import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, CircleCheck, CircleX, Puzzle, Workflow, X } from 'lucide-react'
import { Link, useLocation, useSearch } from 'wouter'

import { api } from '../api/client'
import type { WorkflowCheck, WorkflowEvents } from '../api/types'
import { Button, Select } from '../components/Control'
import { FileText } from '../components/ManifestDetails'
import { Page } from '../components/Page'
import { PageHeading } from '../components/PageHeading'
import { ExampleCards, StartWhen, StepList } from '../components/WorkflowParts'
import { EXAMPLES, STATE_NOTES, uncapitalize, workflowEventsQuery, workflowLabel } from '../lib/workflows'
import { initials } from '../lib/format'
import { cronWords } from '../lib/cron'
import '../agents.css'
import '../workflows.css'

const BLANK = `apiVersion: druks/v1
kind: Workflow
name: say-hello-world
description: Says hello.
runs:
  onDemand: true
steps:
  - name: hello
    run: echo hello
`

function PickEvent({ events, current, text, onChange }: { events: WorkflowEvents, current?: string, text: string, onChange: (value: string) => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [picked, setPicked] = useState(current ?? '')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const choices = Object.entries(events)
  const services = [...new Set(choices.map(([, event]) => event.service))]
  const name = events[picked] ? picked : choices[0]?.[0]
  const choice = name && events[name]
  const service = choice && choice.service

  async function applyEvent(event: string) {
    setBusy(true)
    setError('')
    try {
      const result = await api.changeWorkflowEvent(text, event)
      if (dialog.current?.open) {
        onChange(result.text)
        dialog.current.close()
      }
    } catch (caught) {
      setError((caught as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return <>
    <button className="wf-quiet" type="button" disabled={!choice} onClick={() => dialog.current!.showModal()}>Change</button>
    <dialog ref={dialog} className="druks-dialog agents-dialog wf-event" aria-labelledby="event-title">
      <header className="agents-dialog-head">
        <h2 id="event-title">What starts this workflow?</h2>
        <Button iconOnly variant="quiet" aria-label="Close" onClick={() => dialog.current!.close()}><X size={18} /></Button>
      </header>
      <div className="agents-dialog-body">
        <label className="druks-control-label">Something happens in
          <Select aria-label="Service" value={service} onChange={(event) => setPicked(choices.find(([, one]) => one.service === event.target.value)![0])}>
            {services.map((title) => <option key={title}>{title}</option>)}
          </Select>
        </label>
        <fieldset><legend className="druks-control-label">What happens</legend>
          {choices.filter(([, event]) => event.service === service).map(([key, event]) => {
            const suffix = ` in ${service}`
            return <label key={key}>
              <input type="radio" name="event" checked={key === name} onChange={() => setPicked(key)} />
              {event.label?.endsWith(suffix) ? event.label.slice(0, -suffix.length) : event.label ?? key}
            </label>
          })}
        </fieldset>
        {error && <p role="alert">{error}</p>}
      </div>
      <footer className="agents-dialog-foot">
        <span className="wf-note">{choice && choice.schedule
          ? `Druks checks ${uncapitalize(cronWords(choice.schedule))}.`
          : `${service} tells Druks at once.`}</span>
        <div>
          <Button onClick={() => dialog.current!.close()}>Cancel</Button>
          <Button disabled={busy} variant="primary" onClick={() => void applyEvent(name!)}>Use this</Button>
        </div>
      </footer>
    </dialog>
  </>
}

function FileEditor({ text, kind, busy, problems, onChange }: {
  text: string, kind: string, busy: boolean, problems: WorkflowCheck['problems'], onChange: (value: string) => void
}) {
  const lines = text.split('\n')
  const rows = useRef<HTMLDivElement>(null)
  const [selection, setSelection] = useState<[number, number]>([0, 0])
  const [left, setLeft] = useState(0)
  const inline = problems.some((problem) => problem.line)
  const [start, end] = selection
  const offsets = [0]
  for (const line of lines) offsets.push(offsets.at(-1)! + line.length + 1)

  // Keep the native textarea under the pointer. The messages take space only in the display.
  function align(input: HTMLTextAreaElement, y: number) {
    const items = Array.from(rows.current!.children)
    const index = items.findIndex((item) => item.getBoundingClientRect().bottom > y)
    if (index >= 0) input.style.top = `${(items[index] as HTMLElement).offsetTop - index * 22 - rows.current!.offsetTop}px`
  }

  return <div className={`wf-code-edit${inline ? ' wf-marked' : ''}`}
    onPointerDownCapture={inline ? (event) => align(event.currentTarget.querySelector('textarea')!, event.clientY) : undefined}
    onPointerMove={inline ? (event) => align(event.currentTarget.querySelector('textarea')!, event.clientY) : undefined}>
    <div ref={rows}>
      {lines.map((line, index) => {
        const messages = problems.filter((problem) => problem.line === index + 1)
        const offset = offsets[index]!
        const from = Math.max(0, start - offset)
        const to = Math.max(0, end - offset)
        const caret = start === end && start >= offset && from <= line.length
        return <div key={index} className={messages.length ? 'at' : undefined}>
          <span aria-hidden="true">{index + 1}</span>
          {inline && <span aria-hidden="true" style={{ textIndent: -left }}>
            {line.slice(0, from)}{caret && <i />}<mark>{line.slice(from, to)}</mark>{line.slice(to)}
          </span>}
          {messages.map(({ message }) => <p role="alert" key={message}>{message}</p>)}
        </div>
      })}
    </div>
    <textarea aria-label={kind} value={text} rows={lines.length + 1} wrap="off" spellCheck={false} disabled={busy}
      style={inline ? undefined : { top: 0 }}
      onSelect={({ currentTarget }) => setSelection([currentTarget.selectionStart, currentTarget.selectionEnd])}
      onScroll={({ currentTarget }) => setLeft(currentTarget.scrollLeft)}
      onChange={({ currentTarget }) => {
        setSelection([currentTarget.selectionStart, currentTarget.selectionEnd])
        onChange(currentTarget.value)
      }} />
  </div>
}

export function WorkflowEditorPage({ file }: { file?: string }) {
  const queryClient = useQueryClient()
  const [, navigate] = useLocation()
  const search = new URLSearchParams(useSearch())
  const duplicate = file ? null : search.get('duplicate')
  const example = EXAMPLES.find(({ title }) => !file && !duplicate && title === search.get('example'))
  const source = file || duplicate || example?.title
  const saved = useQuery({
    queryKey: ['page', '', 'workflow-text', file || duplicate, Boolean(duplicate)],
    queryFn: () => duplicate ? api.readWorkflowFile(duplicate, true) : api.readWorkflowFile(file!),
    enabled: Boolean(file || duplicate),
    gcTime: 0,
  })
  const [edited, setEdited] = useState<[string | undefined, string] | null>(null)
  const [busy, setBusy] = useState(false)
  const [checked, setChecked] = useState<{ text: string, result: WorkflowCheck } | null>(null)
  // The preview keeps the last valid file while a person types.
  const [valid, setValid] = useState<WorkflowCheck | null>(null)
  const preview = valid?.manifest
  const slug = preview?.kind === 'Workflow' ? preview.agent : null
  const agents = useQuery({ queryKey: ['agents'], queryFn: api.agents, enabled: Boolean(example || slug) })
  const agent = slug && (agents.data?.find((one) => one.slug === slug)?.name ?? workflowLabel(slug))
  const isReady = file || duplicate ? Boolean(saved.data) : !example || !agents.isPending
  const exampleText = example?.file.replace(/^agent: .*\n/m, agents.data?.[0] ? `agent: ${agents.data[0].slug}\n` : '')
  const text = edited && edited[0] === source ? edited[1] : saved.data?.text ?? exampleText ?? BLANK
  const edit = (value: string) => setEdited([source, value])
  const check = checked?.text === text ? checked.result : undefined
  const problems = check?.problems ?? []
  const lineCount = text.split('\n').length
  // The last marks stay at their lines while a person types, so the text does not jump.
  const marks = checked && checked.text.split('\n').length === lineCount ? checked.result.problems : []
  const general = marks.filter(({ line }) => !line || line > lineCount)
  const badLines = new Set(problems.map(({ line }) => line))
  const kind = saved.data?.kind ?? preview?.kind ?? 'Workflow'
  const readOnly = kind !== 'Workflow' && kind !== 'Step'
  const isStep = kind === 'Step'
  const kept = saved.data?.name
  const base = isStep ? '/workflows/steps' : '/workflows'
  const events = useQuery({ ...workflowEventsQuery, enabled: Boolean(check?.canPickEvent) })
  const starts = preview?.kind === 'Workflow' ? Object.keys(preview.runs?.onEvent ?? {}) : []

  useEffect(() => {
    if (!isReady || readOnly) return
    let isCurrent = true
    const timer = setTimeout(() => {
      api.checkWorkflowFile(text, file ?? null).then((result) => {
        if (!isCurrent) return
        setChecked({ text, result })
        if (result.manifest) setValid(result)
      }, (caught: Error) => isCurrent && setChecked({ text, result: { canPickEvent: false, problems: [{ line: null, message: caught.message }], manifest: null, stepFiles: [] } }))
    }, 400)
    return () => {
      isCurrent = false
      clearTimeout(timer)
    }
  }, [text, file, isReady, readOnly])

  async function save() {
    setBusy(true)
    try {
      if (file) await api.updateWorkflowFile(file, text)
      else await api.createWorkflowFile(text)
      await queryClient.invalidateQueries({ queryKey: ['page', ''] })
      navigate(`${base}/${check!.manifest!.name}`)
    } catch (caught) {
      const refusals = (caught instanceof Error ? caught.message : String(caught)).split('\n')
      setChecked({ text, result: { canPickEvent: false, problems: refusals.map((message) => ({ line: null, message })), manifest: null, stepFiles: [] } })
    } finally {
      setBusy(false)
    }
  }

  const lineWords = [...badLines].filter(Boolean).map((line) => `line ${line}`)
  return (<>
    <Page inset header={
      <>
      <Link className="agents-crumb" href="/workflows"><ArrowLeft size={16} aria-hidden="true" />Workflows</Link>
      <PageHeading
        title={readOnly ? file! : file ? `Edit ${kept ? workflowLabel(kept) : kind.toLowerCase()}` : 'New workflow'}
        description={file ? undefined : 'A workflow does the same steps each time. For work that changes each time, make an agent and talk to it.'}
        icon={isStep ? <Puzzle aria-hidden="true" /> : <Workflow aria-hidden="true" />}
      />
      </>
    }>
      {!file && !duplicate && <><p className="wf-examples-title">Start from an example</p><ExampleCards current={example?.title} /></>}
      {(file || duplicate) && saved.isPending && <p role="status">Loading the file…</p>}
      {saved.isError && !saved.data && <p className="mcp-error" role="alert">{saved.error.message}</p>}
      {isReady && readOnly && <div className="wf-file"><FileText text={text} /></div>}
      {isReady && !readOnly && (
        <div className="wf-editor">
          <div>
            <div className="wf-file">
              <div className="wf-file-head">
                <code>{file ?? (preview ? `${preview.name}.yaml` : 'New file')}</code>
                <a className="druks-action-link" href="https://docs.druks.ai/manifest-files" target="_blank" rel="noreferrer">YAML reference</a>
                {check && (problems.length
                  ? <span className="wf-valid wf-bad"><CircleX size={16} aria-hidden="true" />Not valid</span>
                  : <span className="wf-valid"><CircleCheck size={16} aria-hidden="true" />Valid</span>)}
              </div>
              <FileEditor kind={kind} text={text} busy={busy} problems={marks} onChange={edit} />
            </div>
            {general.length > 0 && (
              <ul className="wf-problems" role="alert">
                {general.map(({ message }) => <li key={message}>{message}</li>)}
              </ul>
            )}
          </div>
          <aside className="druks-panel wf-card wf-reads" aria-labelledby="preview">
            <h2 id="preview">Preview</h2>
            {preview ? <section><strong>{workflowLabel(preview.name)}</strong><p className="wf-note">{preview.description}</p></section>
              : <p className="wf-note">The preview shows the {kind.toLowerCase()} when its file is valid.</p>}
            {agent && <section>
              <h3>Agent</h3>
              <span className="wf-person"><span className="druks-avatar druks-avatar--small" aria-hidden="true">{initials(agent)}</span>{agent}</span>
            </section>}
            {!isStep && <section>
              <h3>When it runs</h3>
              {preview?.kind === 'Workflow' && <StartWhen manifest={preview} schedule={preview.runs?.onSchedule ?? null} isPaused={false} isAdmin />}
              {check?.canPickEvent && <PickEvent current={starts[0]} events={events.data ?? {}} text={text} onChange={edit} />}
              {events.isError && <p role="alert">{events.error.message}</p>}
            </section>}
            {preview?.kind === 'Workflow' && <>
              {preview.inputs?.length ? <section><h3>Inputs</h3><ul>{preview.inputs.map((input) => {
                const name = starts.find((event) => events.data?.[event]?.fields.includes(input.name))
                return <li key={input.name}>{input.label ?? workflowLabel(input.name)}{name && ` (from ${events.data![name]!.service})`}</li>
              })}</ul></section> : null}
              <section><h3>What it does</h3><StepList manifest={preview} stepFiles={valid!.stepFiles} /></section>
            </>}
          </aside>
        </div>
      )}
    </Page>
    {/* Outside the page's scroll, so that the bar never covers the file. */}
    {isReady && !readOnly && (
        <footer className="settings-save-bar wf-save-bar">
          <p className="wf-note">{!check ? 'Checking the file…' : problems.length
            ? `${problems.length === 1 ? '1 problem' : `${problems.length} problems`}${lineWords.length ? `, at ${lineWords.join(' and ')}` : ''}. Fix ${problems.length === 1 ? 'it' : 'them'} to save the file.`
            : isStep ? 'The file is valid. At its next start, Druks uses the change and cancels the live runs of workflows that use this step.'
            : `The file is valid. ${file ? STATE_NOTES.changed : STATE_NOTES.new}`}</p>
          <div>
            <Button onClick={() => navigate(file && kept ? `${base}/${kept}` : '/workflows')} disabled={busy}>Cancel</Button>
            <Button variant="primary" onClick={() => void save()} disabled={busy || !check?.manifest}>Save</Button>
          </div>
        </footer>
    )}
  </>)
}

/** The editor of the workflow whose file the address names in ``file``. The name is an
 * argument of the address, because a path does not hold each character of a file name. */
export function WorkflowEditPage() {
  const file = new URLSearchParams(useSearch()).get('file') ?? ''
  return <WorkflowEditorPage key={file} file={file} />
}
