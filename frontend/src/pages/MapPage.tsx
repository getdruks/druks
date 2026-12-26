import { useQuery } from '@tanstack/react-query'
import { Waypoints } from 'lucide-react'
import { useState } from 'react'

import { Button } from '../components/Control'
import { Page } from '../components/Page'
import { PageHeading } from '../components/PageHeading'
import { SearchField } from '../components/SearchField'
import { WorkflowMap } from '../components/WorkflowMap'
import { workflowMapQuery } from '../lib/workflows'
import '../agents.css'
import '../workflows.css'

export function MapPage() {
  const map = useQuery(workflowMapQuery)
  const [search, setSearch] = useState('')
  return (
    <Page inset className="wf-page" header={
      <PageHeading
        className="agents-heading"
        title="Map"
        description="Before a change, see what it reaches. Click one to see its lines."
        icon={<Waypoints aria-hidden="true" />}
        actions={<SearchField label="Search the map" value={search} onChange={setSearch} />}
      />
    }>
      {map.isPending && <p role="status">Loading the map…</p>}
      {map.isError && <p role="alert">{map.error.message} <Button onClick={() => void map.refetch()}>Try again</Button></p>}
      {map.data && <WorkflowMap parts={map.data} search={search} />}
    </Page>
  )
}
