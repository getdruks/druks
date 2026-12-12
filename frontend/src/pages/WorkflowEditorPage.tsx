import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Workflow } from 'lucide-react'
import { useLocation, useSearch } from 'wouter'

import { api } from '../api/client'
import { Button, Textarea } from '../components/Control'
import { Page } from '../components/Page'
import { PageHeading } from '../components/PageHeading'

const EXAMPLE = `apiVersion: druks/v1
kind: Workflow
name: hello-say-once
description: Says hello.
runs:
  onDemand: true
steps:
  - name: hello
    run: echo hello
`

/** The YAML text of one workflow, for an admin: of a new workflow, or of the workflow
 * that the server keeps in ``file``. */
export function WorkflowEditorPage({ file }: { file?: string }) {
  const queryClient = useQueryClient()
  const [, navigate] = useLocation()
  const saved = useQuery({
    queryKey: ['workflow-text', file],
    queryFn: () => api.readWorkflowFile(file ?? ''),
    enabled: Boolean(file),
    // The editor shows the text of the server each time it opens.
    gcTime: 0,
  })
  const [edited, setEdited] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [refusals, setRefusals] = useState<string[]>([])
  const text = edited ?? (file ? (saved.data?.text ?? '') : EXAMPLE)

  // A refusal of the server has one line for each key that it refuses.
  async function save() {
    setBusy(true)
    setRefusals([])
    try {
      if (file) await api.updateWorkflowFile(file, text)
      else await api.createWorkflowFile(text)
      await queryClient.invalidateQueries({ queryKey: ['page', ''] })
      navigate('/workflows')
    } catch (caught) {
      setRefusals((caught instanceof Error ? caught.message : String(caught)).split('\n'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Page inset className="dui-page" header={
      <PageHeading
        title={file ? 'Edit workflow' : 'New workflow'}
        icon={<Workflow aria-hidden="true" />}
      />
    }>
      {file && saved.isPending && <p role="status">Loading the workflow…</p>}
      {saved.isError && !saved.data && (
        <p className="mcp-error" role="alert">{saved.error.message}</p>
      )}
      {/* A later read that fails keeps the text that the editor holds. */}
      {(!file || saved.data) && (
        <div className="workflow-editor">
          <Textarea
            aria-label="Workflow"
            value={text}
            onChange={(event) => setEdited(event.target.value)}
            spellCheck={false}
            disabled={busy}
          />
          <p className="set-field-help">
            {file
              ? 'Druks runs the change after its next start. That start cancels the live runs of this workflow.'
              : 'Druks runs this workflow after its next start.'}
          </p>
          {refusals.length > 0 && (
            <ul className="mcp-error workflow-refusals" role="alert">
              {refusals.map((refusal) => (
                <li key={refusal}>{refusal}</li>
              ))}
            </ul>
          )}
          <div className="mcp-actions">
            <Button onClick={() => navigate('/workflows')} disabled={busy}>
              Cancel
            </Button>
            <Button variant="primary" onClick={() => void save()} disabled={busy}>
              Save
            </Button>
          </div>
        </div>
      )}
    </Page>
  )
}

/** The editor of the workflow whose file the address names in ``file``. The name is an
 * argument of the address, because a path does not hold each character of a file name. */
export function WorkflowEditPage() {
  const file = new URLSearchParams(useSearch()).get('file') ?? ''
  return <WorkflowEditorPage key={file} file={file} />
}
