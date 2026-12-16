import { AppWindow, Plus } from 'lucide-react'
import { useState } from 'react'
import { Link, useSearch } from 'wouter'

import type { BrowserRecording } from '../api/types'
import { BrowserProfilesPane, NewProfileDialog } from '../components/BrowserProfilesPane'
import { BrowserScreenshot } from '../components/BrowserScreenshot'
import { Button } from '../components/Control'
import { Page } from '../components/Page'
import { PageHeading } from '../components/PageHeading'
import { clockTime } from '../lib/format'
import { useTimezone } from '../lib/preferences'
import { playedTime, recordingDay, recordingTitle, useRecordings } from '../lib/recordings'
import '../agents.css'
import '../workflows.css'
import '../browsers.css'

export function BrowsersPage({ isAdmin, recordings = false }: { isAdmin: boolean; recordings?: boolean }) {
  const [creating, setCreating] = useState(false)
  const site = new URLSearchParams(useSearch()).get('site')
  const listed = useRecordings(recordings && site ? { site } : {})
  const rows = listed.data ?? []
  const live = rows.filter(row => row.isOpen).length

  return (
    <Page inset className="br-page" header={
      <PageHeading
        title="Browsers"
        description="The sites that your agents use, and what they did there."
        icon={<AppWindow aria-hidden="true" />}
        actions={<Button variant="primary" size="compact" onClick={() => setCreating(true)}><Plus size={16} aria-hidden="true" />New profile</Button>}
      />
    }>
      <nav className="druks-tabs br-tabs" aria-label="Browsers">
        <Link className="druks-tab" href="/browsers" aria-current={!recordings ? 'page' : undefined}>Profiles</Link>
        <Link className="druks-tab" href="/browsers/recordings" aria-current={recordings ? 'page' : undefined}>
          Recordings{live > 0 && <span>{live} live</span>}
        </Link>
      </nav>
      {creating && <NewProfileDialog isAdmin={isAdmin} onClose={() => setCreating(false)} />}
      {!recordings && <BrowserProfilesPane isAdmin={isAdmin} recordings={rows} />}
      {recordings && <>
        {site && <p>{site} · <Link href="/browsers/recordings">Show all sites</Link></p>}
        {listed.isPending && <p role="status">Loading recordings…</p>}
        {listed.isError && <p role="alert">Druks could not load recordings. <Button onClick={() => void listed.refetch()}>Try again</Button></p>}
        {listed.isSuccess && !rows.length && (
          <div className="druks-empty-state agents-empty">
            <span className="druks-avatar druks-avatar--large" aria-hidden="true"><AppWindow size={26} /></span>
            <h2>{site ? `No recordings for ${site}` : 'No agent has used a browser yet'}</h2>
            <p>Ask an agent in Chat to look something up on a website. You can watch it work here, and play it back for 7 days.</p>
            <Link className="druks-button druks-button--primary" href="/chat">Open Chat</Link>
          </div>
        )}
        {rows.length > 0 && <RecordingAgenda recordings={rows} />}
      </>}
    </Page>
  )
}

function RecordingAgenda({ recordings }: { recordings: BrowserRecording[] }) {
  const timeZone = useTimezone()
  const groups = new Map<string, BrowserRecording[]>([['Open now', []]])
  for (const row of recordings) {
    const day = row.isOpen ? 'Open now' : recordingDay(row.startedAt, timeZone)
    if (!groups.has(day)) groups.set(day, [])
    groups.get(day)!.push(row)
  }
  return (
    <>
      <div className="wf-agenda">
        {Array.from(groups, ([day, rows]) => rows.length > 0 && (
          <section key={day}>
            <header>
              <h2>{day}</h2>
              {(day === 'Today' || day === 'Yesterday') && (
                <p>{new Date(rows[0]!.startedAt).toLocaleDateString('en-GB', { timeZone, weekday: 'long', day: 'numeric', month: 'long' })}</p>
              )}
            </header>
            <ul>
              {rows.map(row => (
                <li key={row.id}>
                  <Link className="br-row" href={`/browsers/recordings/${row.id}`}>
                    <span className="br-time">{clockTime(row.startedAt, timeZone)}</span>
                    <span className="br-shot">
                      {row.screenshot && <BrowserScreenshot src={row.screenshot.url} alt="" />}
                      {row.isOpen ? <span className="br-now">Live</span> : <span>{playedTime(row.duration)}</span>}
                    </span>
                    <span className="br-words"><strong>{recordingTitle(row)}</strong><small>{[row.site, row.agent].filter(Boolean).join(' · ')}</small></span>
                  </Link>
                </li>
              ))}
            </ul>
          </section>
        ))}
      </div>
      <p className="br-kept">Druks keeps each recording for 7 days.</p>
    </>
  )
}
