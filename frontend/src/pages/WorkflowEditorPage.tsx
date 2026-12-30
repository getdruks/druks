import { useEffect, useLayoutEffect, useRef, useState, type ComponentProps } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, CircleAlert, CircleCheck, CircleDashed, CircleX, Puzzle } from 'lucide-react'
import { Link, useLocation, useSearch } from 'wouter'

import { api } from '../api/client'
import type { WorkflowCheck } from '../api/types'
import { Button } from '../components/Control'
import { FileText } from '../components/ManifestDetails'
import { Page } from '../components/Page'
import { PageHeading } from '../components/PageHeading'
import { ExampleCards, StartWhen, StepList } from '../components/WorkflowParts'
import { WorkflowPanels } from '../components/WorkflowPanels'
import { WorkflowStepList } from '../components/WorkflowStepList'
import { readWorkflow, type WorkflowDraft } from '../lib/workflowFile'
import { declareInputs, firstSentence, stepProblems, workflowSteps, type Panel } from '../lib/workflowSteps'
import { EXAMPLES, LIVE_NOTES, otherFilesNote, STATE_NOTES, workflowAgent, workflowEventsQuery, workflowLabel, workflowMapQuery } from '../lib/workflows'
import { initials } from '../lib/format'
import '../agents.css'
import '../workflows.css'

const BLANK = `apiVersion: druks/v1
kind: Workflow
name:
runs:
  onDemand: true
steps: []
`

function FileEditor({ text, kind, isBusy, problems, onChange }: {
  text: string, kind: string, isBusy: boolean, problems: WorkflowCheck['problems'], onChange: (value: string) => void
}) {
  const lines = text.split(/\r?\n/)
  const rows = useRef<HTMLDivElement>(null)
  const [selection, setSelection] = useState<[number, number]>([0, 0])
  const [left, setLeft] = useState(0)
  const isInline = problems.some((problem) => problem.line)
  const [start, end] = selection
  const offsets = [0]
  for (const line of lines) offsets.push(offsets.at(-1)! + line.length + 1)

  // Keep the native textarea under the pointer. The messages take space only in the display.
  function align(input: HTMLTextAreaElement, y: number) {
    const items = Array.from(rows.current!.children)
    const index = items.findIndex((item) => item.getBoundingClientRect().bottom > y)
    if (index >= 0) input.style.top = `${(items[index] as HTMLElement).offsetTop - index * 22 - rows.current!.offsetTop}px`
  }

  return <div className={`wf-code-edit${isInline ? ' wf-marked' : ''}`}
    onPointerDownCapture={isInline ? (event) => align(event.currentTarget.querySelector('textarea')!, event.clientY) : undefined}
    onPointerMove={isInline ? (event) => align(event.currentTarget.querySelector('textarea')!, event.clientY) : undefined}>
    <div ref={rows}>
      {lines.map((line, index) => {
        const messages = problems.filter((problem) => problem.line === index + 1)
        const offset = offsets[index]!
        const from = Math.max(0, start - offset)
        const to = Math.max(0, end - offset)
        const caret = start === end && start >= offset && from <= line.length
        return <div key={index} className={messages.length ? 'at' : undefined}>
          <span aria-hidden="true">{index + 1}</span>
          {isInline && <span aria-hidden="true" style={{ textIndent: -left }}>
            {line.slice(0, from)}{caret && <i />}<mark>{line.slice(from, to)}</mark>{line.slice(to)}
          </span>}
          {messages.map(({ message }) => <p role="alert" key={message}>{message}</p>)}
        </div>
      })}
    </div>
    <textarea aria-label={kind} value={lines.join('\n')} rows={lines.length + 1} wrap="off" spellCheck={false} disabled={isBusy}
      style={isInline ? undefined : { top: 0 }}
      onSelect={({ currentTarget }) => setSelection([currentTarget.selectionStart, currentTarget.selectionEnd])}
      onScroll={({ currentTarget }) => setLeft(currentTarget.scrollLeft)}
      onChange={({ currentTarget }) => {
        setSelection([currentTarget.selectionStart, currentTarget.selectionEnd])
        onChange(text.includes('\r\n') ? currentTarget.value.replaceAll('\n', '\r\n') : currentTarget.value)
      }} />
  </div>
}

type Selection = { panel: Panel, name?: string }

function select(file: WorkflowDraft | null, panel: Panel): Selection {
  return { panel, name: typeof panel === 'number' ? file?.steps[panel]?.name : undefined }
}

/** The panel of ``selection`` in ``file``. A step that an edit of the YAML moved has its name at
 * another place. */
function findPanel(file: WorkflowDraft, { panel, name }: Selection) {
  if (select(file, panel).name === name) return panel
  const index = file.steps.findIndex((step) => step.name === name)
  return index < 0 ? panel : index
}

export function WorkflowEditorPage({ file, watcher }: { file?: string, watcher?: string }) {
  const search = new URLSearchParams(useSearch())
  const source = file ?? watcher ?? search.get('duplicate') ?? search.get('copy') ?? search.get('example')
  return <Editor key={source} file={file} watcher={watcher} />
}

/** The editor of the file ``file`` of the folder, or of a new file. ``watcher`` names a watcher
 * that comes with a service, whose file it shows for reading only. */
function Editor({ file, watcher }: { file?: string, watcher?: string }) {
  const queryClient = useQueryClient()
  const [location, navigate] = useLocation()
  const search = new URLSearchParams(useSearch())
  const duplicate = file ? null : search.get('duplicate')
  const copy = file || watcher ? null : search.get('copy')
  const watcherName = watcher ?? copy
  const example = EXAMPLES.find(({ title }) => !file && !duplicate && !watcherName && title === search.get('example'))
  const saved = useQuery({
    // A saved copy can replace the watcher of the service, and the server then gives no file for it.
    // So the save does not read this file again with the queries of the page.
    queryKey: watcherName ? ['watcher', watcherName] : ['page', '', 'workflow-text', file || duplicate, Boolean(duplicate)],
    queryFn: () => watcherName ? api.readWatcher(watcherName) : duplicate ? api.readWorkflowFile(duplicate, true) : api.readWorkflowFile(file!),
    enabled: Boolean(file || duplicate || watcherName),
    gcTime: 0,
  })
  // ``changedAt`` is of the text that the edit began from: a refetch can bring a newer one.
  const [edited, setEdited] = useState<{ text: string, changedAt?: string } | null>(null)
  const [failure, setFailure] = useState<string | null>(null)
  const [isBusy, setIsBusy] = useState(false)
  const [checked, setChecked] = useState<{ text: string, result: WorkflowCheck } | null>(null)
  // The preview keeps the last valid file while a person types.
  const [valid, setValid] = useState<WorkflowCheck | null>(null)
  const preview = valid?.manifest
  const choice = preview?.kind === 'Workflow' ? preview.agent : null
  const agents = useQuery({ queryKey: ['agents'], queryFn: api.agents, enabled: !saved.data?.kind || saved.data.kind === 'Workflow' || Boolean(example || choice) })
  const agent = choice && workflowAgent(choice, agents.data ?? [])
  const isReady = file || duplicate || watcherName ? Boolean(saved.data) : !example || !agents.isPending
  const publicAgent = agents.data?.find((one) => !one.isPrivate)
  const exampleText = example?.file.replace(/^agent: .*\n/m, publicAgent ? `agent: ${publicAgent.slug}\n` : '')
  const text = edited?.text ?? saved.data?.text ?? exampleText ?? BLANK
  const check = checked?.text === text ? checked.result : undefined
  const hasRun = check?.manifest?.kind === 'Watcher' && Boolean(check.manifest.run)
  const problems = check?.problems ?? []
  const lineCount = text.split('\n').length
  // The last marks stay at their lines while a person types, so the text does not jump.
  const marks = checked && checked.text.split('\n').length === lineCount ? checked.result.problems : []
  const general = marks.filter(({ line }) => !line || line > lineCount)
  const badLines = new Set(problems.map(({ line }) => line))
  const kind = saved.data?.kind ?? preview?.kind ?? 'Workflow'
  const isReadOnly = Boolean(watcher) || (Boolean(file) && kind !== 'Workflow' && kind !== 'Step')
  const isStep = kind === 'Step'
  const isWatcher = Boolean(watcherName) || kind === 'Watcher'
  const list = isWatcher ? '/watchers' : '/workflows'
  const savedName = saved.data?.name
  const base = isStep ? '/workflows/steps' : '/workflows'
  const hasTabs = !isReadOnly && kind === 'Workflow'
  const events = useQuery({ ...workflowEventsQuery, enabled: hasTabs })
  const map = useQuery({ ...workflowMapQuery, enabled: hasTabs })
  const draft = hasTabs ? readWorkflow(text) : null
  // An edit of the start reads both, so the form waits for them.
  const workflow = draft && events.data && map.data ? workflowSteps(draft, events.data, map.data) : null
  const issues = workflow ? stepProblems(workflow, problems) : []
  const first = issues[0]
  const isYaml = !hasTabs || search.get('tab') === 'yaml' || (!draft && search.get('tab') !== 'steps')
  const [selection, setSelection] = useState<Selection | null>(null)
  const [isOpen, setIsOpen] = useState(false)
  const [undo, setUndo] = useState<{ text: string, panel: Panel, message: string } | null>(null)
  const focus = useRef<'panel' | 'name' | 'row' | null>(null)
  const firstPanel = file && draft?.steps.length ? 0 : 'start'
  const selectedPanel = draft && selection ? findPanel(draft, selection) : selection?.panel ?? firstPanel
  const panel = typeof selectedPanel === 'number' && !draft?.steps[selectedPanel] ? 'start' : selectedPanel
  const title = typeof first?.panel === 'number' ? workflow?.steps[first.panel]?.title : null

  function tab(name: string) {
    const params = new URLSearchParams(search)
    params.set('tab', name)
    return `${location}?${params}`
  }

  function show(panel: Panel, file = draft) {
    focus.current = 'panel'
    setSelection(select(file, panel))
    setIsOpen(true)
  }

  useLayoutEffect(() => {
    const target = focus.current
    if (!target || isYaml) return
    focus.current = null
    if (target === 'row') document.getElementById(`wf-row-${panel}`)?.focus()
    // This button shows only where the panel takes the place of the list.
    else if (target === 'panel') document.querySelector<HTMLElement>('.wf-back')?.focus()
    else document.querySelector<HTMLInputElement>('.wf-title input')?.select()
  })

  function editYaml(value: string) {
    if (hasTabs && search.get('tab') !== 'yaml') navigate(tab('yaml'), { replace: true })
    if (!selection && typeof panel === 'number') setSelection(select(draft, panel))
    edit(value)
  }

  function edit(value: string) {
    if (value !== text) {
      setEdited({ text: value, changedAt: edited ? edited.changedAt : saved.data?.changedAt })
      setUndo(null)
      setFailure(null)
    }
  }

  const editForm: ComponentProps<typeof WorkflowPanels>['onEdit'] = (value, options = {}) => {
    if (text === value || isBusy) return
    const next = readWorkflow(value)
    const updated = next && workflowSteps(next, events.data ?? {}, map.data ?? {})
    edit(updated ? declareInputs(value, workflow!, updated) : value)
    if (options.undo) setUndo({ text, panel, message: options.undo })
    setSelection(select(next, options.panel ?? panel))
    if (options.focusName) focus.current = 'name'
  }

  const starts = preview?.kind === 'Workflow' ? Object.entries(preview.runs?.onEvent ?? {}) : []

  useEffect(() => {
    if (!isReady || isReadOnly) return
    let isCurrent = true
    const timer = setTimeout(() => {
      api.checkWorkflowFile(text, file ?? null).then((result) => {
        if (!isCurrent) return
        setChecked({ text, result })
        if (result.manifest) setValid(result)
      }, (caught: Error) => isCurrent && setChecked({ text, result: { problems: [{ line: null, path: null, message: caught.message }], manifest: null, stepFiles: [], replacedWatchers: [] } }))
    }, 400)
    return () => {
      isCurrent = false
      clearTimeout(timer)
    }
  }, [text, file, isReady, isReadOnly])

  async function save() {
    setIsBusy(true)
    setFailure(null)
    try {
      if (file) await api.updateWorkflowFile(file, text, (edited ?? saved.data!).changedAt!)
      else await api.createWorkflowFile(text)
      await queryClient.invalidateQueries({ queryKey: ['page', ''] })
      if (check!.manifest!.kind === 'Watcher') {
        await queryClient.invalidateQueries({ queryKey: workflowEventsQuery.queryKey })
        navigate('/watchers')
      } else navigate(`${base}/${check!.manifest!.name}`)
    } catch (caught) {
      setFailure(caught instanceof Error ? caught.message : String(caught))
    } finally {
      setIsBusy(false)
    }
  }

  const lineWords = [...badLines].filter(Boolean).map((line) => `line ${line}`)
  // With an app server, a save installs the folder at once, with these other changed files.
  const otherFiles = check?.otherChangedFiles
  return (<>
    <Page inset className="wf-edit-page" header={
      <>
      <Link className="agents-crumb" href={list}><ArrowLeft size={16} aria-hidden="true" />{isWatcher ? 'Watchers' : 'Workflows'}</Link>
      <PageHeading
        title={isReadOnly ? file ?? workflowLabel(watcher!) : copy ? 'New watcher' : !file ? 'New workflow' : isStep ? `Edit ${savedName ? workflowLabel(savedName) : 'step'}` : savedName ? workflowLabel(savedName) : file}
        description={file ? draft?.description : watcherName
          ? 'This watcher comes with its service, so it does not change here. A copy is a new file of the manifests folder.'
          : 'A workflow does the same steps each time. For work that changes each time, make an agent and talk to it.'}
        icon={isStep ? <Puzzle aria-hidden="true" /> : undefined}
        actions={watcher && saved.data && <Link className="druks-button druks-button--primary druks-button--compact" href={`/workflows/new?copy=${encodeURIComponent(watcher)}`}>Copy</Link>}
      />
      </>
    }>
      {!file && !duplicate && !watcherName && <><p className="wf-examples-title">Start from an example</p><ExampleCards current={example?.title} onSelect={() => {
        setEdited(null)
        setUndo(null)
        setFailure(null)
        setSelection(null)
        setIsOpen(false)
      }} /></>}
      {(file || duplicate || watcherName) && saved.isPending && <p role="status">Loading the file…</p>}
      {saved.isError && !saved.data && <p className="mcp-error" role="alert">{saved.error.message}</p>}
      {isReady && isReadOnly && <div className="wf-file"><FileText text={text} /></div>}
      {isReady && hasTabs && <nav className="druks-tabs wf-tabs" aria-label="Workflow editor">
        <Link className="druks-tab" href={tab('steps')} aria-current={!isYaml ? 'page' : undefined}>Steps</Link>
        <Link className="druks-tab" href={tab('yaml')} aria-current={isYaml ? 'page' : undefined}>YAML</Link>
      </nav>}
      {isReady && !isYaml && [events, map, agents].map((query, index) => query.isError && <p key={index} role="alert">{query.error.message}
        {' '}<Button onClick={() => void query.refetch()}>Try again</Button></p>)}
      {isReady && !isYaml && (workflow ? <div inert={isBusy} className={`wf-step-editor ${isOpen ? 'wf-open' : 'wf-shut'}`}>
          <WorkflowStepList workflow={workflow} agents={agents.data ?? []} events={events.data ?? {}} panel={panel} problems={issues} timezone={valid?.timezone} onOpen={show} />
          <WorkflowPanels workflow={workflow} events={events.data ?? {}} panel={panel} agents={agents.data ?? []} timezone={valid?.timezone}
            isSaved={Boolean(file && savedName)} text={text} problems={issues.filter((issue) => issue.panel === panel)}
            onEdit={editForm} onYaml={() => navigate(tab('yaml'))} onBack={() => {
              focus.current = 'row'
              setIsOpen(false)
            }} />
        </div>
        : !draft ? <p className="wf-note">Fix the YAML first.</p>
          : (events.isPending || map.isPending) && <p role="status">Loading the steps…</p>)}
      {isReady && !isReadOnly && isYaml && (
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
              <FileEditor kind={kind} text={text} isBusy={isBusy} problems={marks} onChange={editYaml} />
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
            {kind === 'Workflow' && <section>
              <h3>When it runs</h3>
              {preview?.kind === 'Workflow' && <StartWhen manifest={preview} schedule={preview.runs?.onSchedule ?? null} isPaused={false} isAdmin />}
              {events.isError && <p role="alert">{events.error.message}</p>}
            </section>}
            {preview?.kind === 'Workflow' && <>
              {preview.inputs?.length ? <section><h3>Inputs</h3><ul>{preview.inputs.map((input) => {
                const start = starts.find(([event, options]) => input.type === 'agent'
                  ? Object.hasOwn(options.inputs ?? {}, input.name)
                  : events.data?.[event]?.inputs.some((entry) => entry.name === input.name))
                const service = start && events.data?.[start[0]]?.service
                return <li key={input.name}>{input.label ?? workflowLabel(input.name)}{service && ` (from ${service})`}</li>
              })}</ul></section> : null}
              <section><h3>What it does</h3><StepList manifest={preview} stepFiles={valid!.stepFiles} /></section>
            </>}
          </aside>
        </div>
      )}
    </Page>
    {/* Outside the page's scroll, so that the bar never covers the file. */}
    {isReady && !isReadOnly && (
        <footer className="settings-save-bar wf-save-bar">
          {failure ? <p className="wf-note wf-feedback" role="alert">
            <CircleX className="wf-bad" size={16} aria-hidden="true" />{failure}
          </p>
            : !isYaml && undo ? <p className="wf-note wf-feedback">
            <CircleCheck size={16} aria-hidden="true" />{undo.message}
            <span><button type="button" className="wf-quiet" disabled={isBusy} onClick={() => {
              edit(undo.text)
              show(undo.panel, readWorkflow(undo.text))
            }}>Undo</button></span>
          </p>
            : !isYaml && first ? <p className="wf-note wf-feedback">
              {first.wrong ? <CircleAlert className="wf-bad" size={16} aria-hidden="true" /> : <CircleDashed size={16} aria-hidden="true" />}
              {first.panel !== null ? <button type="button" onClick={() => show(first.panel!)}>
                {title && `${title}: `}{firstSentence(first.message)}
              </button> : <span>{first.message} <button className="wf-quiet" onClick={() => navigate(tab('yaml'))}>Open the YAML</button></span>}
            </p>
            : <p className="wf-note wf-feedback" role={isBusy && otherFiles ? 'status' : undefined}>{!check ? 'Checking the file…' : isBusy && otherFiles ? 'Druks puts the change in use. This takes a moment.' : problems.length
            ? `${problems.length === 1 ? '1 problem' : `${problems.length} problems`}${lineWords.length ? `, at ${lineWords.join(' and ')}` : ''}. Fix ${problems.length === 1 ? 'it' : 'them'} to save the file.`
            : isStep ? `The file is valid. ${otherFiles ? 'A save uses the change at once' : 'At its next start, Druks uses the change'} and cancels the live runs of workflows that use this step. ${otherFilesNote(otherFiles ?? [])}`
            : check.manifest!.kind === 'Watcher' ? <>
              {hasRun ? <CircleAlert className="wf-bad" size={16} aria-hidden="true" /> : <CircleCheck size={16} aria-hidden="true" />}
              {hasRun ? "Druks cannot save a watcher with 'run' here. Write the watcher with 'call', or install it on the server." : `Ready to save. Druks uses the file ${otherFiles ? 'at once' : 'after its next start'}.`}
              {' '}{check.replacedWatchers.length
                ? `It replaces the ${check.replacedWatchers.length === 1 ? 'watcher' : 'watchers'} ${new Intl.ListFormat('en-GB').format(check.replacedWatchers.map(workflowLabel))} of the service, because it has the same name or event.`
                : 'It runs next to the other watchers, when a workflow or a record takes its event.'}
              {' '}{otherFilesNote(otherFiles ?? [])}
            </>
            : <><CircleCheck size={16} aria-hidden="true" />Ready to save. {(otherFiles ? LIVE_NOTES : STATE_NOTES)[file ? 'changed' : 'new']} {otherFilesNote(otherFiles ?? [])}</>}</p>}
          <div>
            <Button onClick={() => navigate(file && savedName ? `${base}/${savedName}` : list)} disabled={isBusy}>Cancel</Button>
            <Button variant="primary" onClick={() => void save()} disabled={isBusy || !check?.manifest || Boolean(problems.length) || hasRun}>Save</Button>
          </div>
        </footer>
    )}
  </>)
}

/** The editor of the workflow whose file the address names in ``file``, or the file of the
 * watcher of a service that the address names in ``watcher``. The name is an
 * argument of the address, because a path does not hold each character of a file name. */
export function WorkflowEditPage() {
  const search = new URLSearchParams(useSearch())
  const watcher = search.get('watcher')
  if (watcher) return <WorkflowEditorPage key={watcher} watcher={watcher} />
  const file = search.get('file') ?? ''
  return <WorkflowEditorPage key={file} file={file} />
}
