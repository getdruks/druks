import RFB from '@novnc/novnc'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AppWindow, ChevronLeft, Maximize, Pause, Play } from 'lucide-react'
import { useEffect, useRef, useState, type Ref } from 'react'
import { Link, useLocation } from 'wouter'

import { api } from '../api/client'
import type { BrowserEntry, BrowserRecordingDetail } from '../api/types'
import { chatApi } from '../chat/api'
import { getUnansweredMessage } from '../chat/state'
import { BrowserScreenshot } from '../components/BrowserScreenshot'
import { Button } from '../components/Control'
import { Page } from '../components/Page'
import { clockTime } from '../lib/format'
import { useTimezone } from '../lib/preferences'
import { playedTime, recordingTime, recordingTitle } from '../lib/recordings'
import '../browsers.css'

export function RecordingPage({ id }: { id: string }) {
  const [, navigate] = useLocation()
  const timeZone = useTimezone()
  const client = useQueryClient()
  const query = useQuery({
    queryKey: ['browserRecording', id],
    queryFn: () => api.browserRecording(id),
    refetchInterval: ({ state }) => state.data?.isOpen ? 2000 : false,
    retry: false,
  })
  const remove = useMutation({
    mutationFn: () => api.deleteBrowserRecording(id),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['browserRecordings'] })
      navigate('/browsers/recordings', { replace: true })
      client.removeQueries({ queryKey: ['browserRecording', id] })
    },
  })
  const recording = query.data
  const stop = useMutation({
    mutationFn: async ({ conversationId, runId }: BrowserRecordingDetail) => {
      if (conversationId) {
        const chat = await chatApi.get(conversationId)
        const message = getUnansweredMessage(chat.messages)
        if (!message) throw new Error('The agent is idle in this chat.')
        await chatApi.stop(chat.id, message.id)
      } else if (runId) {
        await api.cancelRun(runId, 'Stopped from Browsers.')
      }
    },
    onSuccess: () => { void query.refetch() },
  })
  return (
    <Page inset className="br-page">
      <Link className="br-back" href="/browsers/recordings"><ChevronLeft size={16} aria-hidden="true" />Recordings</Link>
      {query.isPending && <p role="status">Loading recording…</p>}
      {query.isError && <p role="alert">Druks could not open this recording. <Button onClick={() => void query.refetch()}>Try again</Button></p>}
      {recording && !query.isError && <>
        <header className="br-head">
          <div>
            <h1>{recordingTitle(recording)}</h1>
            <p>
              {recording.agent && `${recording.agent} · `}
              {recording.isOpen
                ? `Started at ${clockTime(recording.startedAt, timeZone)}`
                : `${recordingTime(recording.startedAt, timeZone)} · Druks keeps it until ${new Date(recording.expiresAt).toLocaleDateString('en-GB', { timeZone, day: 'numeric', month: 'long' })}`}
            </p>
          </div>
          <div>
            {recording.conversationId && <Link className="druks-button druks-button--compact" href={`/chat/${recording.conversationId}`}>Open the chat</Link>}
            {recording.runId && <Link className="druks-button druks-button--compact" href={`/runs/${recording.runId}`}>Open the run</Link>}
            {recording.isOpen && (recording.conversationId || recording.runId) && (
              <Button size="compact" disabled={stop.isPending} onClick={() => stop.mutate(recording)}>Stop the agent</Button>
            )}
            {recording.canDelete && !recording.isOpen && (
              <Button variant="quiet" size="compact" disabled={remove.isPending} onClick={() => {
                if (window.confirm('Delete this recording?')) remove.mutate()
              }}>Delete</Button>
            )}
          </div>
        </header>
        {stop.isSuccess && recording.isOpen && <p role="status">Druks asked the agent to stop. The browser can stay open for 15 minutes.</p>}
        {(remove.error || stop.error) && <p role="alert">{(remove.error ?? stop.error)?.message}</p>}
        <Player key={recording.isOpen ? 'live' : 'playback'} recording={recording} />
      </>}
    </Page>
  )
}

function LiveScreen({ id }: { id: string }) {
  const canvas = useRef<HTMLDivElement>(null)
  const [disconnected, setDisconnected] = useState(false)
  useEffect(() => {
    const scheme = window.location.protocol === 'https:' ? 'wss' : 'ws'
    const url = `${scheme}://${window.location.host}/api/browsers/recordings/${encodeURIComponent(id)}/ws`
    const client = new RFB(canvas.current!, url)
    client.viewOnly = true
    client.scaleViewport = true
    client.resizeSession = false
    const disconnect = () => setDisconnected(true)
    client.addEventListener('disconnect', disconnect)
    return () => {
      client.removeEventListener('disconnect', disconnect)
      client.disconnect()
    }
  }, [id])
  return (
    <div className="br-live">
      <div ref={canvas} aria-label="Live browser screen" role="img" />
      {disconnected && <p role="status">The screen disconnected. Open the recording again.</p>}
    </div>
  )
}

/** The seconds that the ring of a click shows. */
const CLICK_SECONDS = 0.7

function ScreenRecording({ entry, time, ref, hidden }: {
  entry: BrowserEntry
  time: number
  ref?: Ref<HTMLVideoElement>
  hidden?: boolean
}) {
  const { click, screenshot, step } = entry
  const seconds = time - entry.elapsed
  return (
    <div className="br-video" hidden={hidden}>
      {/* A screen recording ends at the last change of the page, so its last frame is short.
          Chrome can then keep the first frame on the screen. A seek to the end shows the last frame. */}
      <video ref={ref} src={entry.screenRecording!.url} poster={screenshot?.url} aria-label={step ?? 'The page between two steps'} muted playsInline preload="auto"
        onEnded={event => { event.currentTarget.currentTime = event.currentTarget.duration }} />
      {click && seconds >= click.elapsed && seconds < click.elapsed + CLICK_SECONDS && (
        <svg viewBox={`0 0 ${click.pageWidth} ${click.pageHeight}`} aria-hidden="true">
          <circle className="br-click" cx={click.x} cy={click.y} r={34} />
        </svg>
      )}
    </div>
  )
}

function Player({ recording }: { recording: BrowserRecordingDetail }) {
  const { entries, duration, isOpen } = recording
  const [position, setPosition] = useState(0)
  const [speed, setSpeed] = useState(1)
  const [chosenStep, setChosenStep] = useState<BrowserEntry>()
  const [playing, setPlaying] = useState(() => !isOpen && !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches)
  const screen = useRef<HTMLDivElement>(null)
  const current = useRef<HTMLLIElement>(null)
  const video = useRef<HTMLVideoElement>(null)
  const time = isOpen ? duration : position
  const steps = entries.filter(entry => entry.step)
  const step = steps.findLast(entry => entry.elapsed <= time) ?? steps[0]
  const shots = entries.filter(entry => entry.screenRecording || entry.screenshot)
  const shot = shots.findLast(entry => entry.elapsed <= time)
  const next = shots.find(entry => entry.elapsed > time)
  const nextScreenshot = next && !next.screenRecording ? next.screenshot : null
  const isPlaying = playing && position < duration
  const isShowingScreenshot = !!shot?.screenshot && (shot === chosenStep || position >= duration)

  function toggle() {
    if (position >= duration) setPosition(0)
    setPlaying(!isPlaying)
    setChosenStep(undefined)
  }

  function jump(at: number, choice?: BrowserEntry) {
    setPosition(at)
    setPlaying(false)
    setChosenStep(choice)
  }

  useEffect(() => {
    if (!isPlaying) return
    let previous = performance.now()
    const timer = window.setInterval(() => {
      const now = performance.now()
      const delta = (now - previous) * speed / 1000
      previous = now
      const player = video.current
      // A video that runs sets the time, so a slow download does not cut it.
      const at = player && !player.ended && !player.error ? shot!.elapsed + player.currentTime : null
      setPosition(value => Math.min(duration, at === null ? value + delta : Math.max(value, at)))
    }, 50)
    return () => clearInterval(timer)
  }, [isPlaying, duration, speed, shot])

  useEffect(() => {
    const player = video.current
    if (!player) return
    player.playbackRate = speed
    if (isPlaying && !player.ended) {
      player.play().catch((error: Error) => {
        // Some phones start a video only after a tap.
        if (error.name === 'NotAllowedError') setPlaying(false)
      })
    } else if (!player.paused) player.pause()
  }, [shot, isPlaying, speed])

  useEffect(() => {
    if (video.current && !isPlaying) video.current.currentTime = position - shot!.elapsed
  }, [shot, isPlaying, position])

  useEffect(() => {
    if (nextScreenshot && !isOpen) new Image().src = nextScreenshot.url
  }, [nextScreenshot, isOpen])

  useEffect(() => {
    const item = current.current
    const list = item?.parentElement
    if (item && list) {
      const top = item.offsetTop
      if (top < list.scrollTop) list.scrollTop = top
      if (top + item.offsetHeight > list.scrollTop + list.clientHeight) {
        list.scrollTop = top + item.offsetHeight - list.clientHeight
      }
    }
  }, [step])

  useEffect(() => {
    if (isOpen) return
    function onKey(event: KeyboardEvent) {
      if (event.altKey || event.metaKey || event.ctrlKey) return
      if (screen.current?.closest('[hidden]') || document.querySelector('dialog[open]')) return
      if (event.target instanceof HTMLElement && event.target.closest('input:not([type=range]), textarea, select')) return
      if (event.key === ' ') {
        if (event.target instanceof HTMLElement && event.target.closest('button')) return
        toggle()
      } else if (event.key === 'ArrowLeft') {
        const previousStep = steps[steps.indexOf(step!) - 1]
        jump(previousStep?.elapsed ?? 0, previousStep)
      } else if (event.key === 'ArrowRight') {
        const nextStep = steps[steps.indexOf(step!) + 1]
        jump(nextStep?.elapsed ?? duration, nextStep)
      } else return
      event.preventDefault()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

  return (
    <div className="br-player">
      <div className="br-screen" ref={screen}>
        <div className="br-address"><AppWindow size={15} aria-hidden="true" /><span>{step?.address || recording.site}</span></div>
        {recording.hasScreen ? <LiveScreen id={recording.id} />
          : shot?.screenRecording && !isOpen && !isShowingScreenshot ? null
          : shot?.screenshot ? <BrowserScreenshot src={shot.screenshot.url} alt={step?.step ?? recording.site ?? 'The page'} />
          : <p className="br-missing">No screenshot for this step.</p>}
        {!isOpen && [shot, next].map(entry => entry?.screenRecording && (
          <ScreenRecording key={entry.screenRecording.id} entry={entry} time={time} ref={entry === shot ? video : undefined} hidden={entry === next || isShowingScreenshot} />
        ))}
        <div className="br-controls">
          {isOpen ? <>
            <span className="br-now">Live</span>
            <span className="br-live-time">{playedTime(duration)}</span>
          </> : <>
            <Button iconOnly variant="quiet" size="compact" aria-label={isPlaying ? 'Pause' : 'Play'} disabled={!duration} onClick={toggle}>
              {isPlaying ? <Pause size={16} /> : <Play size={16} />}
            </Button>
            <span>{playedTime(position)}</span>
            <span className="br-scrub">
              <input aria-label="Playback position" type="range" min={0} max={duration} step="any" value={position} onChange={event => jump(Number(event.target.value))} />
            </span>
            <span>{playedTime(duration)}</span>
            <Button variant="quiet" size="compact" aria-label={`Playback speed ${speed}×`} onClick={() => setSpeed(speed === 4 ? 1 : speed * 2)}>{speed}×</Button>
          </>}
          <Button iconOnly variant="quiet" size="compact" aria-label="Full screen" onClick={() => {
            if (document.fullscreenElement) void document.exitFullscreen()
            else void screen.current?.requestFullscreen()
          }}><Maximize size={16} /></Button>
        </div>
      </div>
      <section className="br-steps" aria-labelledby="steps">
        <h2 id="steps">{isOpen ? 'What the agent does' : 'What the agent did'}</h2>
        <ol>
          {steps.map((entry, index) => {
            const [verb] = entry.step!.split(' ', 1)
            const words = <><span>{playedTime(entry.elapsed)}</span><span><span>{verb}</span>{entry.step!.slice(verb!.length)}</span></>
            return (
              <li key={index} ref={entry === step ? current : undefined}>
                {isOpen
                  ? <div className="br-step" aria-current={entry === step || undefined}>{words}</div>
                  : <button type="button" className="br-step" aria-current={entry === step || undefined} onClick={() => jump(entry.elapsed, entry)}>{words}</button>}
              </li>
            )
          })}
        </ol>
      </section>
    </div>
  )
}
