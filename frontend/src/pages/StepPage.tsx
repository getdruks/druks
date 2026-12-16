import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, Pencil } from 'lucide-react'
import { Link } from 'wouter'

import { ManifestDetails } from '../components/ManifestDetails'
import { Page } from '../components/Page'
import { editPath, workflowMapQuery } from '../lib/workflows'
import '../agents.css'
import '../workflows.css'

export function StepPage({ name }: { name: string }) {
  const map = useQuery(workflowMapQuery)
  const part = map.data?.[`Step:${name}`]
  return <Page inset>
    <Link className="agents-crumb" href="/workflows?tab=map"><ArrowLeft size={16} aria-hidden="true" />Workflows</Link>
    {map.isPending && <p role="status">Loading the step…</p>}
    {map.isError && <p role="alert">{map.error.message}</p>}
    {map.isSuccess && !part && <p>No step has this name.</p>}
    {part && map.data && <>
      <header className="wf-detail-head">
        <div>
          <h1>{part.title}<span className="druks-badge">Shared step</span></h1>
          <p>{part.description}</p>
        </div>
        <Link className="druks-button" href={editPath(part.file!)}><Pencil size={16} aria-hidden="true" />{part.problems ? 'Fix the file' : 'Edit'}</Link>
      </header>
      <ManifestDetails part={part} parts={map.data} />
    </>}
  </Page>
}
