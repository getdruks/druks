import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import type { WorkflowMap, WorkflowMapPart } from '../api/types'
import { MapPage } from './MapPage'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

function renderMap(parts: WorkflowMap) {
  vi.spyOn(api, 'listWorkflowEvents').mockResolvedValue({})
  vi.spyOn(api, 'readWorkflowMap').mockResolvedValue(parts)
  render(<QueryClientProvider client={new QueryClient()}><MapPage /></QueryClientProvider>)
}

describe('MapPage', () => {
  it('searches the map and keeps the links to invalid files and idle watchers', async () => {
    const watcher: WorkflowMapPart = {
      kind: 'Watcher', name: 'incidents', title: 'Incidents', file: 'incidents.yaml', description: null,
      uses: [], workflows: [], records: {}, problems: 0, agentId: null, inputs: [], outputs: [],
      event: 'status.incident', live: 0, isIdle: true, hasSignIn: false, isConnected: false,
    }
    renderMap({
      'Watcher:incidents': watcher,
      'Workflow:digest': { ...watcher, kind: 'Workflow', name: 'digest', title: 'Digest', file: 'digest.yaml', event: null, isIdle: false, problems: 1 },
    })

    await screen.findByRole('button', { name: /Digest/ })
    expect(screen.getByRole('heading', { name: 'Map' })).toBeTruthy()
    expect(screen.getByText('Pick a name to see what a change to it reaches.')).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'New workflow' })).toBeNull()
    const [invalid, idle] = screen.getAllByRole('button', { name: 'Show' })
    fireEvent.click(invalid!)
    fireEvent.click(screen.getByRole('button', { name: /Digest/ }))
    expect(screen.getByRole('link', { name: 'Open' }).getAttribute('href')).toBe('/workflows/edit?file=digest.yaml')
    fireEvent.click(idle!)
    fireEvent.click(screen.getByRole('button', { name: /Incidents/ }))
    expect(screen.getByRole('link', { name: 'Open' }).getAttribute('href')).toBe('/workflows/edit?file=incidents.yaml')
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search the map' }), { target: { value: 'digest' } })
    expect(screen.getByText('1 of 2 match “digest”.')).toBeTruthy()
    expect(screen.getByText('Show the other 1').closest('details')?.open).toBe(false)
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'absent' } })
    expect(screen.getByText('Nothing matches “absent”.')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Show all' }))
    expect(screen.getByRole('button', { name: /Incidents/ })).toBeTruthy()
  })

  it('opens the file of a watcher from the map, and the watcher of a service where the list opens it', async () => {
    const part: WorkflowMapPart = {
      kind: 'Watcher', name: 'gmail-new-emails', title: 'Gmail new emails', file: null, description: null,
      uses: [], workflows: [], records: {}, problems: 0, agentId: null, inputs: [], outputs: [],
      event: 'gmail.email_received', live: 0, isIdle: false, hasSignIn: false, isConnected: false,
    }
    renderMap({
      'Watcher:gmail-new-emails': part,
      'Watcher:acme-billing-mail': { ...part, name: 'acme-billing-mail', title: 'Acme billing mail', file: 'acme-billing-mail.yaml', event: 'acme.billing_mail' },
    })

    fireEvent.click(await screen.findByRole('button', { name: /Gmail new emails/ }))
    const servicePart = within(screen.getByRole('region', { name: 'Gmail new emails' }))
    expect(servicePart.getByRole('link', { name: 'Open' }).getAttribute('href')).toBe('/workflows/edit?watcher=gmail-new-emails')
    fireEvent.click(screen.getByRole('button', { name: /Acme billing mail/ }))
    const localPart = within(screen.getByRole('region', { name: 'Acme billing mail' }))
    expect(localPart.getByRole('link', { name: 'Open' }).getAttribute('href')).toBe('/workflows/edit?file=acme-billing-mail.yaml')
  })

  it('says on the map what starts a workflow', async () => {
    const workflow = { name: 'digest', runs: { onDemand: true, onSchedule: '0 9 * * *' }, timezone: 'UTC', record: null, uses: [], steps: {}, live: 0 }
    renderMap({
      'Workflow:digest': {
        kind: 'Workflow', name: 'digest', title: 'Digest', file: 'digest.yaml', description: null,
        uses: [], workflows: [workflow], records: {}, problems: 0, agentId: null, inputs: [], outputs: [],
        event: null, live: 0, isIdle: false, hasSignIn: false, isConnected: false,
      },
    })

    expect(await screen.findByText('Every day at 09:00 (UTC), or when a person starts it')).toBeTruthy()
  })

  it('keeps the workflow that starts a file out of the list of workflows it starts', async () => {
    const source: WorkflowMapPart = {
      kind: 'Workflow', name: 'digest', title: 'Digest', file: 'digest.yaml', description: null,
      uses: [], workflows: [], records: {}, problems: 0, agentId: null, inputs: [], outputs: [],
      event: null, live: 0, isIdle: false, hasSignIn: false, isConnected: false,
    }
    const notify = { name: 'notify', runs: { onWorkflowFinished: ['digest'] }, record: null, uses: ['Workflow:digest'], steps: {}, live: 0 }
    renderMap({
      'Workflow:digest': source,
      'Workflow:notify': { ...source, name: 'notify', title: 'Notify', uses: notify.uses, workflows: [notify] },
    })
    expect(await screen.findByText('After “Digest”')).toBeTruthy()
    expect(screen.queryByText('Starts')).toBeNull()
  })

  it('shows each user of a picked step, also through another workflow, until Escape', async () => {
    const part: WorkflowMapPart = {
      kind: 'Step', name: 'send', title: 'Send', file: 'send.yaml', description: 'Sends mail.',
      uses: [], workflows: [], records: {}, problems: 0, agentId: null, inputs: [], outputs: [],
      event: null, live: 0, isIdle: false, hasSignIn: false, isConnected: false,
    }
    const workflow = { name: 'notify', runs: {}, record: null, uses: ['Step:send'], steps: {}, live: 1 }
    renderMap({
      'Step:send': part,
      'Workflow:notify': { ...part, kind: 'Workflow', name: 'notify', title: 'Notify', uses: workflow.uses, workflows: [workflow], live: 1 },
      'App:reports': { ...part, kind: 'App', name: 'reports', title: 'Reports', uses: ['Workflow:notify'] },
    })
    fireEvent.click(await screen.findByRole('button', { name: /Send Used by/ }))
    const card = within(screen.getByRole('region', { name: 'Send' }))
    expect(card.getByText('A change to it reaches 2.')).toBeTruthy()
    expect(card.getByRole('button', { name: 'Reports' })).toBeTruthy()
    expect(card.getByRole('button', { name: 'Notify' })).toBeTruthy()
    expect(card.getByText('1 task is running now.')).toBeTruthy()
    expect(card.getByRole('link', { name: 'Open' }).getAttribute('href')).toBe('/workflows/steps/send')
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByRole('region', { name: 'Send' })).toBeNull()
  })
})
