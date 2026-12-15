import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { CircleCheck, CircleX, Workflow } from 'lucide-react'
import { useLocation, useSearch } from 'wouter'

import { api } from '../api/client'
import type { WorkflowCheck, WorkflowManifest } from '../api/types'
import { Button } from '../components/Control'
import { Page } from '../components/Page'
import { PageHeading } from '../components/PageHeading'
import { StartWhen, StepList } from '../components/WorkflowParts'
import { EXAMPLES, workflowLabel } from '../lib/workflows'
import { ExampleCards } from './WorkflowsPage'
import '../agents.css'
import '../workflows.css'

const BLANK = `apiVersion: druks/v1
kind: Workflow
name: say-hello
description: Says hello.
runs:
  onDemand: true
steps:
  - name: hello
    run: echo hello
`

/** The text of one workflow, for an admin: of a new workflow, or of the workflow that the
 * server keeps in ``file``. The server checks the text while the admin writes it. */
export function WorkflowEditorPage({ file }: { file?: string }) {
  const queryClient = useQueryClient()
  const [, navigate] = useLocation()
  const search = useSearch()
  const example = EXAMPLES.find(({ title }) => title === new URLSearchParams(search).get('example'))
  const saved = useQuery({
    queryKey: ['page', '', 'workflow-text', file],
    queryFn: () => api.readWorkflowFile(file ?? ''),
    enabled: Boolean(file),
    // The editor shows the text of the server each time it opens.
    gcTime: 0,
  })
  // An example names an agent. The person gets it with the first agent that they have.
  const agents = useQuery({ queryKey: ['agents'], queryFn: api.agents, enabled: Boolean(example) })
  // An edit belongs to the example that it started from, so another example starts again.
  const [edited, setEdited] = useState<[string | undefined, string] | null>(null)
  const [busy, setBusy] = useState(false)
  // The check of a text. Save waits for the check of the text that the editor holds.
  const [checked, setChecked] = useState<{ text: string, result: WorkflowCheck } | null>(null)
  const [preview, setPreview] = useState<WorkflowManifest | null>(null)
  // The name in the first text that passes the check: the saved name, which a new name in
  // the text does not change.
  const [kept, setKept] = useState('')
  // A later read that fails keeps the text that the editor holds.
  const isReady = file ? Boolean(saved.data) : !example || !agents.isPending
  const exampleText = example && example.file.replace(/^agent: .*\n/m, agents.data?.[0] ? `agent: ${agents.data[0].slug}\n` : '')
  const text = edited && edited[0] === example?.title ? edited[1] : (file ? (saved.data?.text ?? '') : (exampleText ?? BLANK))
  const lines = text.split('\n')
  // The check of an older text says nothing of the text that the editor holds.
  const check = checked?.text === text ? checked.result : undefined
  const problems = check?.problems ?? []
  const badLines = new Set(problems.map((problem) => problem.line))

  useEffect(() => {
    if (!isReady) return
    let isCurrent = true
    const timer = setTimeout(() => {
      api.checkWorkflowFile(text, file ?? '').then((result) => {
        if (!isCurrent) return
        setChecked({ text, result })
        if (result.manifest) setPreview(result.manifest)
        setKept((name) => name || (result.manifest?.name ?? ''))
      }, (caught: Error) => isCurrent && setChecked({ text, result: { problems: [{ line: null, message: caught.message }], manifest: null } }))
    }, 400)
    return () => {
      isCurrent = false
      clearTimeout(timer)
    }
  }, [text, file, isReady])

  // A refusal of the server has one line for each key that it refuses.
  async function save() {
    setBusy(true)
    try {
      if (file) await api.updateWorkflowFile(file, text)
      else await api.createWorkflowFile(text)
      await queryClient.invalidateQueries({ queryKey: ['page', ''] })
      navigate(`/workflows/${check!.manifest!.name}`)
    } catch (caught) {
      const refusals = (caught instanceof Error ? caught.message : String(caught)).split('\n')
      setChecked({ text, result: { problems: refusals.map((message) => ({ line: null, message })), manifest: null } })
    } finally {
      setBusy(false)
    }
  }

  const lineWords = [...badLines].filter(Boolean).map((line) => `line ${line}`)
  return (<>
    <Page inset header={
      <PageHeading
        title={file ? `Edit ${kept ? workflowLabel(kept) : 'workflow'}` : 'New workflow'}
        description={file ? undefined : 'A workflow does the same steps each time. For work that changes each time, make an agent and talk to it.'}
        icon={<Workflow aria-hidden="true" />}
      />
    }>
      {!file && <><p className="wf-examples-title">Start from an example</p><ExampleCards current={example?.title} /></>}
      {file && saved.isPending && <p role="status">Loading the workflow…</p>}
      {saved.isError && !saved.data && <p className="mcp-error" role="alert">{saved.error.message}</p>}
      {isReady && (
        <div className="wf-editor">
          <div>
            <div className="wf-file">
              <div className="wf-file-head">
                <code>{file ?? 'New file'}</code>
                {check && (problems.length
                  ? <span className="wf-valid wf-bad"><CircleX size={16} aria-hidden="true" />Not valid</span>
                  : <span className="wf-valid"><CircleCheck size={16} aria-hidden="true" />Valid</span>)}
              </div>
              <div className="wf-code-edit">
                <div aria-hidden="true">{lines.map((_, index) => <span key={index} className={badLines.has(index + 1) ? 'at' : undefined}>{index + 1}</span>)}</div>
                <textarea aria-label="Workflow" value={text} rows={lines.length + 1} wrap="off" spellCheck={false} disabled={busy} onChange={(event) => setEdited([example?.title, event.target.value])} />
              </div>
            </div>
            {problems.length > 0 && (
              <ul className="wf-problems" role="alert">
                {problems.map((problem) => <li key={`${problem.line} ${problem.message}`}>{problem.line ? `Line ${problem.line}: ` : ''}{problem.message}</li>)}
              </ul>
            )}
          </div>
          <aside className="druks-panel wf-card wf-reads" aria-labelledby="preview">
            <h2 id="preview">Preview</h2>
            {preview ? (
              <>
                <section><strong>{workflowLabel(preview.name)}</strong><p className="wf-note">{preview.description}</p></section>
                <section><h3>When it runs</h3><StartWhen manifest={preview} schedule={preview.runs?.onSchedule ?? null} isPaused={false} /></section>
                {preview.inputs?.length ? <section><h3>Inputs</h3><ul>{preview.inputs.map((input) => <li key={input.name}>{input.label ?? workflowLabel(input.name)}</li>)}</ul></section> : null}
                <section><h3>Steps</h3><StepList manifest={preview} /></section>
              </>
            ) : <p className="wf-note">The preview shows the workflow when its file is valid.</p>}
          </aside>
        </div>
      )}
    </Page>
    {/* Outside the page's scroll, so that the bar never covers the file. */}
    {isReady && (
        <footer className="settings-save-bar wf-save-bar">
          <p className="wf-note">{!check ? 'Checking the file…' : problems.length
            ? `${problems.length === 1 ? '1 problem' : `${problems.length} problems`}${lineWords.length ? `, at ${lineWords.join(' and ')}` : ''}. Fix ${problems.length === 1 ? 'it' : 'them'} to save the file.`
            : `The file is valid. ${file ? 'Druks runs the change after its next start. That start cancels the live runs of this workflow.' : 'Druks runs this workflow after its next start.'}`}</p>
          <div>
            <Button onClick={() => navigate(file && kept ? `/workflows/${kept}` : '/workflows')} disabled={busy}>Cancel</Button>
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
