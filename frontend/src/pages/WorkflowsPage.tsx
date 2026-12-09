import { useQuery } from '@tanstack/react-query'
import { Workflow } from 'lucide-react'

import { api } from '../api/client'
import { Button } from '../components/Control'
import { Page } from '../components/Page'
import { PageHeading } from '../components/PageHeading'
import { Blocks } from '../druksui/Blocks'
import { PagesContext } from '../druksui/pages'

/** The Workflow files that run on demand. They belong to no app, so this page is the platform's. */
export function WorkflowsPage() {
  // A refresh of the page after an action reads every key under ['page', app], and
  // this page's app is ''.
  const files = useQuery({ queryKey: ['page', '', 'workflows'], queryFn: api.readWorkflowFiles })
  const page = files.data?.page
  return (
    <Page inset className="dui-page" header={
      <PageHeading
        title={page?.title ?? 'Workflows'}
        description={page?.description}
        icon={<Workflow aria-hidden="true" />}
      />
    }>
      {files.isPending && <p role="status">Loading workflows…</p>}
      {files.isError && (
        <div role="alert">
          <p>Cannot read the Workflow files.</p>
          <Button onClick={() => void files.refetch()}>Retry</Button>
        </div>
      )}
      {files.data && (
        <PagesContext.Provider value={{ app: '', pages: [], operations: files.data.operations }}>
          <Blocks blocks={files.data.page.blocks} />
        </PagesContext.Provider>
      )}
    </Page>
  )
}
