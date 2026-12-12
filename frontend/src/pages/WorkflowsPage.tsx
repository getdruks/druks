import { useQuery } from '@tanstack/react-query'
import { Workflow } from 'lucide-react'

import { api } from '../api/client'
import { Button } from '../components/Control'
import { Page } from '../components/Page'
import { PageHeading } from '../components/PageHeading'
import { Blocks } from '../druksui/Blocks'
import { Controls } from '../druksui/DataBlocks'
import { PagesContext } from '../druksui/pages'

/** The workflows that belong to no app, so this page is the platform's. The server gives
 * an admin each workflow with its controls, and each other account the ones that run on demand. */
export function WorkflowsPage() {
  // A refresh of the page after an action reads every key under ['page', app], and
  // this page's app is ''.
  const files = useQuery({ queryKey: ['page', '', 'workflows'], queryFn: api.readWorkflowFiles })
  const page = files.data?.page
  return (
    <PagesContext.Provider value={{ app: '', pages: [], operations: files.data?.operations ?? [] }}>
      <Page inset className="dui-page" header={
        <PageHeading
          title={page?.title ?? 'Workflows'}
          description={page?.description}
          icon={<Workflow aria-hidden="true" />}
          actions={page?.controls.length ? <Controls controls={page.controls} /> : undefined}
        />
      }>
        {files.isPending && <p role="status">Loading workflows…</p>}
        {files.isError && (
          <div role="alert">
            <p>Cannot read the workflows.</p>
            <Button onClick={() => void files.refetch()}>Retry</Button>
          </div>
        )}
        {page && <Blocks blocks={page.blocks} />}
      </Page>
    </PagesContext.Provider>
  )
}
