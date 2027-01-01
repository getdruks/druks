import { useQuery } from '@tanstack/react-query'

import { Button } from '../components/Control'
import { Page } from '../components/Page'
import { EmptyPanel } from '../druksui/Blocks'
import { WorkflowMap } from '../components/WorkflowMap'
import { workflowMapQuery } from '../lib/workflows'
import '../workflows.css'

export function MapPage() {
  const map = useQuery(workflowMapQuery)
  return (
    <Page inset className="dui-page wf-map" header={
      <header>
        <h1 className="dui-title">Map</h1>
        <p className="dui-description">Pick a name to see what a change to it reaches.</p>
      </header>
    }>
      {map.isPending && <p role="status">Loading the map…</p>}
      {map.isError && <EmptyPanel failed title="This page did not load" description="Druks could not read it. Try again.">
        <Button onClick={() => void map.refetch()}>Try again</Button>
      </EmptyPanel>}
      {map.data && <WorkflowMap parts={map.data} />}
    </Page>
  )
}
