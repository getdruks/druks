import { useState } from 'react'
import { ChartNoAxesCombined, CircleAlert, RefreshCw } from 'lucide-react'
import { Link } from 'wouter'

import { calendarDaysSince, clockTime, formatTokenCount, money, relTime, secondsUntil } from '../lib/format'
import { harnessColors } from '../lib/harnessColors'
import { useTimezone } from '../lib/preferences'
import { usageTone } from '../lib/usageHealth'
import { useTicker } from '../lib/useTicker'
import { useUsage, useUsageHistory, useUsageToday } from '../lib/useUsage'
import { PageHeading } from './PageHeading'
import type {
  UsageProviderHistory,
  UsageProviderSummary,
  UsageProviderToday,
  UsageHistoryPoint,
  UsageMetric,
  UsageTodayResponse,
} from '../api/types'

type ProviderUsage = UsageProviderSummary & { mainExhausted: boolean }

interface QuotaWindow {
  label: string
  metric: UsageMetric
  points: UsageHistoryPoint[] | undefined
}

/** Provider capacity and consumption from the operator’s runs. */
export function UsagePanel() {
  const { data, isLoading, isError, refresh, refetch, isFetching } = useUsage()
  const { data: history } = useUsageHistory()
  const { data: today } = useUsageToday()
  const [refreshing, setRefreshing] = useState(false)
  const [refreshError, setRefreshError] = useState(false)

  if (isLoading) {
    return (
      <section className="us-col">
        <PageHeading title="Usage" icon={<ChartNoAxesCombined aria-hidden="true" />} actions={<span className="us-note" role="status">Loading…</span>} />
      </section>
    )
  }

  async function handleRefresh() {
    setRefreshing(true)
    setRefreshError(false)
    try {
      await refresh()
    } catch {
      setRefreshError(true)
    } finally {
      setRefreshing(false)
    }
  }

  const providers = (data?.providers ?? []).map((usage): ProviderUsage => ({
    ...usage,
    mainExhausted: usage.mainLimitReached ?? (
      usage.fiveHour?.percentLeft === 0
      || usage.weeks.some((metric) => !metric.model && metric.percentLeft === 0)
    ),
  }))
  const harnessColor = harnessColors(providers.map((provider) => provider.id))
  const needsProvider = Boolean(data && !isError && providers.every((provider) => !provider.connected))

  return (
    <section className="us-col">
      <PageHeading
        title="Usage"
        icon={<ChartNoAxesCombined aria-hidden="true" />}
        actions={
          <button
            type="button"
            className="druks-button druks-button--compact"
            onClick={() => void handleRefresh()}
            disabled={refreshing || isFetching}
          >
            <RefreshCw size={16} aria-hidden="true" />
            {refreshing ? 'Refreshing…' : 'Refresh'}
          </button>
        }
      />

      {(isError || refreshError) && (
        <div className="us-read-error" role="alert">
          <p>Could not refresh Usage. {data ? 'The last successful read remains visible.' : 'No usage data is available.'}</p>
          <button className="druks-button" disabled={isFetching || refreshing} onClick={() => {
            if (refreshError) void handleRefresh()
            else void refetch()
          }}>Retry</button>
        </div>
      )}
      {needsProvider ? (
        <div className="druks-empty-state">
          <h2>Connect an AI provider to see usage</h2>
          <p>Once connected, your provider capacity and Druks activity will appear here.</p>
          <Link href="/settings/providers" className="druks-button druks-button--primary">Connect provider</Link>
        </div>
      ) : <>
        <ExhaustionAlert providers={providers} />
        <div className="us-grid">
          {providers.map((usage) => (
            <ProviderPanel
              key={usage.id}
              usage={usage}
              color={harnessColor[usage.id]}
              history={history?.providers.find((h) => h.id === usage.id)}
              today={today?.providers.find((t) => t.id === usage.id)}
            />
          ))}
        </div>
      </>}
      {today && <TodaySection today={today} providers={providers} />}
    </section>
  )
}


interface Exhausted {
  provider: string
  label: string
  windowLabel: string
  resetsAt: string | null
  model: string | null
  reserve: UsageMetric | null
}

function findExhausted(usage: ProviderUsage): Exhausted | null {
  if (!usage.available || usage.unlimited) return null
  const windows = usage.weeks.map((metric) => ({ label: 'weekly', metric }))
  if (usage.fiveHour) windows.unshift({ label: '5-hour', metric: usage.fiveHour })

  const empty = windows.filter(({ metric }) => metric.percentLeft === 0)
  const mainEmpty = empty.find(({ metric }) => !metric.model)
  const exhausted = usage.mainExhausted
    ? mainEmpty
    : empty.find(({ metric }) => metric.model)
  if (!exhausted) return null
  return {
    provider: usage.id,
    label: usage.label,
    windowLabel: exhausted.label,
    resetsAt: exhausted.metric.resetsAt,
    model: exhausted.metric.model,
    reserve: usage.reserve,
  }
}

function hasCapacity(usage: ProviderUsage): boolean {
  if (!usage.available) return false
  if (usage.unlimited) return true
  const windows = usage.fiveHour ? [usage.fiveHour, ...usage.weeks] : usage.weeks
  const hasRoom = windows.some((metric) => metric.percentLeft !== null && metric.percentLeft > 0)
  return !usage.mainExhausted && hasRoom
}

function ExhaustionAlert({ providers }: { providers: ProviderUsage[] }) {
  const timezone = useTimezone()
  const exhaustedWindows = providers
    .map(findExhausted)
    .filter((window): window is Exhausted => window !== null)
  const exhausted = exhaustedWindows.find((window) => !window.model) ?? exhaustedWindows[0] ?? null
  if (!exhausted) return null

  const { label, model, reserve, resetsAt, windowLabel } = exhausted
  const alternative = providers.find((h) => h.id !== exhausted.provider && hasCapacity(h))
  const reset = resetsAt ? `the reset (${resetTime(resetsAt, timezone)})` : 'the reset'

  return (
    <div className="us-alert" role="alert">
      <CircleAlert size={20} aria-hidden="true" />
      <div>
        <h2>{model ?? label} {windowLabel} limit reached</h2>
        {model ? (
          <p>Runs on {model} wait and go on after {reset}. Other {label} models still have quota.</p>
        ) : reserve?.percentLeft ? (
          <p>The main {label} quota is used up until {reset}. The reserve quota has {reserve.percentLeft}% left.</p>
        ) : (
          <p>
            Runs that use {label} wait and go on after {reset}.{' '}
            {alternative ? `${alternative.label} still has quota for new work.` : 'No other provider has quota left.'}
          </p>
        )}
      </div>
    </div>
  )
}


function ProviderPanel({
  usage,
  color,
  history,
  today,
}: {
  usage: ProviderUsage
  color: string | undefined
  history: UsageProviderHistory | undefined
  today: UsageProviderToday | undefined
}) {
  const [rawOpen, setRawOpen] = useState(false)

  if (!usage.connected) {
    return (
      <section className="us-card" aria-label={usage.label}>
        <div className="druks-empty-state">
          <h2>{usage.label}</h2>
          <p>Connect {usage.label} to see your quota.</p>
          <Link href="/settings/providers" className="druks-button druks-button--primary">
            Connect {usage.label}
          </Link>
        </div>
      </section>
    )
  }

  return (
    <section className="us-card us-prov">
      <header className="us-prov-head">
        <div>
          <h2 className="us-prov-name">
            <span className="us-dot" style={{ background: color }} aria-hidden="true" />
            {usage.label}
          </h2>
          <p className="us-note us-prov-account">
            {usage.providerEmail && <span>{usage.providerEmail}</span>}{' '}
            {usage.ageSeconds !== null && <span>Updated {relTime(usage.ageSeconds)}</span>}
          </p>
        </div>
        {usage.planTier && <span className="us-prov-plan druks-badge">{usage.planTier}</span>}
      </header>

      {!usage.available ? (
        <p>{describeIdle(usage)}</p>
      ) : usage.unlimited ? (
        <UnmeteredWindow today={today} />
      ) : (
        <>
          {usage.fiveHour && (
            <WindowRow label="5-hour window" metric={usage.fiveHour} points={history?.fiveHour} />
          )}
          <WindowCarousel usage={usage} history={history} />
        </>
      )}

      {usage.stale && (
        <p className="us-prov-warn">
          This reading is more than 24 hours old. Check that {usage.label} still signs in.
        </p>
      )}

      {(!usage.available || usage.error) && usage.rawOutput && (
        <details
          className="usage-raw"
          open={rawOpen}
          onToggle={(e) => setRawOpen((e.target as HTMLDetailsElement).open)}
        >
          <summary>Raw /status output</summary>
          <pre className="usage-raw-pre mono">{usage.rawOutput}</pre>
        </details>
      )}
    </section>
  )
}

/** Which window binds — closest to exhaustion, whichever stops work first. */
function indexOfBinding(weeks: UsageMetric[]): number {
  let binding = 0
  weeks.forEach((week, index) => {
    const room = week.percentLeft ?? Infinity
    if (room < (weeks[binding]?.percentLeft ?? Infinity)) binding = index
  })
  return binding
}

/** The weekly windows, then the reserve quota, one at a time. */
function WindowCarousel({
  usage,
  history,
}: {
  usage: ProviderUsage
  history: UsageProviderHistory | undefined
}) {
  const bindingIndex = indexOfBinding(usage.weeks)
  const [selectedIndex, setSelectedIndex] = useState(bindingIndex)
  const windows = usage.weeks.map((metric): QuotaWindow => ({
    label: metric.model || usage.weeks.length > 1 ? `Weekly · ${metric.model ?? 'All models'}` : 'Weekly',
    metric,
    points: history?.weeks.find((week) => week.model === metric.model)?.points,
  }))
  if (usage.reserve) windows.push({ label: 'Reserve quota', metric: usage.reserve, points: history?.reserve })
  const currentIndex = selectedIndex < windows.length ? selectedIndex : bindingIndex
  const current = windows[currentIndex]
  if (!current) return null
  const previousIndex = (currentIndex - 1 + windows.length) % windows.length
  const nextIndex = (currentIndex + 1) % windows.length
  return (
    <div>
      <WindowRow {...current} />
      {windows.length > 1 && (
        <div className="us-week-pages">
          <button
            type="button"
            className="us-week-arrow druks-button druks-button--compact druks-button--icon-only"
            aria-label="Previous window"
            onClick={() => setSelectedIndex(previousIndex)}
          >
            ‹
          </button>
          <div className="us-week-dots">
            {windows.map((window, index) => (
              <button
                key={index}
                type="button"
                className="us-week-dot"
                aria-label={`Show window ${index + 1} of ${windows.length}: ${window.label}`}
                aria-current={index === currentIndex ? 'true' : undefined}
                onClick={() => setSelectedIndex(index)}
              />
            ))}
          </div>
          <button
            type="button"
            className="us-week-arrow druks-button druks-button--compact druks-button--icon-only"
            aria-label="Next window"
            onClick={() => setSelectedIndex(nextIndex)}
          >
            ›
          </button>
        </div>
      )}
    </div>
  )
}


function WindowRow({ label, metric, points }: QuotaWindow) {
  const timezone = useTimezone()
  const { percentLeft, resetsAt } = metric
  useTicker(Boolean(resetsAt))

  if (percentLeft === null) {
    return (
      <div className="us-win">
        <div className="us-win-top">
          <span className="us-win-label">{label}</span>
          <span className="us-win-pct">—</span>
        </div>
      </div>
    )
  }

  const secondsToReset = resetsAt ? Math.max(0, Math.round(secondsUntil(resetsAt))) : 0
  const hoursLeft = hoursToEmpty(points ?? [], percentLeft)

  return (
    <div className="us-win">
      <div className="us-win-top">
        <span className="us-win-label">{label}</span>
        <span className="us-win-pct">
          <b className={`h-${usageTone(percentLeft)}`}>{percentLeft}%</b> left
        </span>
      </div>
      <Bar pctLeft={percentLeft} />
      {resetsAt && (
        <div className="us-win-foot">
          <span className="us-note">Resets {resetTime(resetsAt, timezone)} · in {fmtDur(secondsToReset)}</span>
          {hoursLeft && hoursLeft * 3600 < secondsToReset ? (
            <span className="us-pace">Runs out in about {fmtHours(hoursLeft)}</span>
          ) : null}
        </div>
      )}
    </div>
  )
}

/**
 * Unmetered plan: the quota windows are synthesized permanently-full
 * buckets, so a quota bar would read 100% forever. Show a full bar
 * (capacity genuinely is always available) plus actual consumption
 * from run records — that's the number worth watching.
 */
function UnmeteredWindow({ today }: { today: UsageProviderToday | undefined }) {
  return (
    <div className="us-win">
      <div className="us-win-top">
        <span className="us-win-label">Unlimited plan</span>
        <span className="us-win-pct"><b className="h-ok">No limit</b></span>
      </div>
      <Bar pctLeft={100} />
      {today && (
        <p className="us-note">
          Used today: {money(today.spendUsd + today.chatSpendUsd)} ·{' '}
          {formatTokenCount(today.tokens + today.chatTokens)} tokens · {fmtCount(today.runs, 'run')} ·{' '}
          {fmtCount(today.chatTurns, 'chat turn')}
        </p>
      )}
    </div>
  )
}

export function Bar({ pctLeft }: { pctLeft: number }) {
  return (
    <div
      className="us-bar"
      role="progressbar"
      aria-label="Quota left"
      aria-valuenow={pctLeft}
      aria-valuemin={0}
      aria-valuemax={100}
    >
      <div className={`us-bar-fill fill-${usageTone(pctLeft)}`} style={{ width: `${pctLeft}%` }} />
    </div>
  )
}


function TodaySection({ today, providers }: { today: UsageTodayResponse; providers: ProviderUsage[] }) {
  const harnessColor = harnessColors(today.providers.map((provider) => provider.id))

  return (
    <>
      <h2 className="us-section-title">Spend today</h2>
      <div className="us-today">
        <SpendTable today={today} providers={providers} harnessColor={harnessColor} />
        <HoursTile today={today} harnessColor={harnessColor} />
      </div>
    </>
  )
}

function SpendTable({
  today,
  providers,
  harnessColor,
}: {
  today: UsageTodayResponse
  providers: ProviderUsage[]
  harnessColor: Record<string, string>
}) {
  const sum = (pick: (h: UsageProviderToday) => number) =>
    today.providers.reduce((total, h) => total + pick(h), 0)
  return (
    <div className="dui-table-scroll us-spend">
      <table className="dui-table us-spend-table">
        <thead>
          <tr>
            <th scope="col">Provider</th>
            <th scope="col" data-align="end">Workflow runs</th>
            <th scope="col" data-align="end">Chat</th>
            <th scope="col" data-align="end">Tokens</th>
            <th scope="col" data-align="end">Total</th>
          </tr>
        </thead>
        <tbody>
          {today.providers.map((h) => {
            const total = h.spendUsd + h.chatSpendUsd
            return (
              <tr key={h.id} className={total + h.tokens + h.chatTokens === 0 ? 'is-zero' : ''}>
                <th scope="row">
                  <span className="us-dot" style={{ background: harnessColor[h.id] }} aria-hidden="true" />
                  {providers.find((provider) => provider.id === h.id)?.label ?? h.id}
                </th>
                <td data-align="end">
                  {money(h.spendUsd)}
                  <div className="us-spend-count">{fmtCount(h.runs, 'run')}</div>
                </td>
                <td data-align="end">
                  {money(h.chatSpendUsd)}
                  <div className="us-spend-count">{fmtCount(h.chatTurns, 'turn')}</div>
                </td>
                <td data-align="end">{formatTokenCount(h.tokens + h.chatTokens)}</td>
                <td data-align="end">{money(total)}</td>
              </tr>
            )
          })}
        </tbody>
        <tfoot>
          <tr>
            <th scope="row">Total</th>
            <td data-align="end">
              {money(sum((h) => h.spendUsd))}
              <div className="us-spend-count">{fmtCount(sum((h) => h.runs), 'run')}</div>
            </td>
            <td data-align="end">
              {money(sum((h) => h.chatSpendUsd))}
              <div className="us-spend-count">{fmtCount(sum((h) => h.chatTurns), 'turn')}</div>
            </td>
            <td data-align="end">{formatTokenCount(sum((h) => h.tokens + h.chatTokens))}</td>
            <td data-align="end">{money(sum((h) => h.spendUsd + h.chatSpendUsd))}</td>
          </tr>
        </tfoot>
      </table>
    </div>
  )
}

function HoursTile({
  today,
  harnessColor,
}: {
  today: UsageTodayResponse
  harnessColor: Record<string, string>
}) {
  const stacked = Array.from({ length: 24 }, (_, i) =>
    today.providers.reduce((sum, h) => sum + (h.hours[i] ?? 0) + (h.chatHours[i] ?? 0), 0),
  )
  const max = Math.max(...stacked)

  return (
    <div className="us-card us-hours">
      <div className="us-hours-top">
        {/* The server splits the hours in its own timezone, not in the person's. */}
        <h3>Spend per hour <span className="us-note">{today.timezone}</span></h3>
        <div className="us-hours-legend us-note">
          <span><span className="us-hours-key" />Workflow runs</span>
          <span><span className="us-hours-key is-chat" />Chat</span>
        </div>
      </div>
      {max ? <>
        <div className="us-hours-chart">
          {stacked.map((v, i) => (
            <div
              key={i}
              className="us-hour-bar"
              style={{ height: `${v && Math.max((v / max) * 100, 6)}%` }}
              title={`${String(i).padStart(2, '0')}:00 · ${money(v)}`}
            >
              {today.providers.flatMap((h) =>
                [
                  { key: `${h.id}-runs`, amount: h.hours[i] ?? 0, chat: false },
                  { key: `${h.id}-chat`, amount: h.chatHours[i] ?? 0, chat: true },
                ].map(
                  (segment) =>
                    segment.amount > 0 && (
                      <div
                        key={segment.key}
                        className={`us-hour-seg ${segment.chat ? 'is-chat' : ''}`}
                        style={{ height: `${(segment.amount / v) * 100}%`, backgroundColor: harnessColor[h.id] }}
                      />
                    ),
                ),
              )}
            </div>
          ))}
        </div>
        <div className="us-hours-axis us-note">
          <span>00:00</span>
          <span>06:00</span>
          <span>12:00</span>
          <span>18:00</span>
          <span>24:00</span>
        </div>
      </> : <p className="us-note">No finished runs or chat turns today.</p>}
    </div>
  )
}


/** A reset as "today, 15:11" or "21 Dec, 05:49". */
function resetTime(iso: string, timeZone: string): string {
  const reset = new Date(iso)
  const day = calendarDaysSince(reset, timeZone)
    ? reset.toLocaleDateString('en-GB', { timeZone, day: 'numeric', month: 'short' })
    : 'today'
  return `${day}, ${clockTime(iso, timeZone)}`
}

function fmtDur(s: number): string {
  const d = Math.floor(s / 86400)
  const h = Math.floor((s % 86400) / 3600)
  const m = Math.floor((s % 3600) / 60)
  const sec = s % 60
  if (d > 0) return `${d}d ${h}h`
  if (h > 0) return `${h}h ${String(m).padStart(2, '0')}m`
  if (m > 0) return `${m}m ${String(sec).padStart(2, '0')}s`
  return `${sec}s`
}

/**
 * The hours until the quota is empty at the pace of its scrape history. The
 * pace counts from the highest point, because a reset fills the quota again. A
 * drain of less than 15 minutes shows no pace.
 */
function hoursToEmpty(points: UsageHistoryPoint[], percentLeft: number): number | null {
  const last = points.at(-1)
  if (!last) return null
  const peak = points.reduce((highest, point) => (point.pct > highest.pct ? point : highest))
  const hours = (Date.parse(last.t) - Date.parse(peak.t)) / 3_600_000
  return hours < 0.25 ? null : (percentLeft * hours) / (peak.pct - last.pct)
}

function fmtHours(h: number): string {
  const minutes = Math.max(1, Math.round(h * 60))
  if (minutes < 60) return `${minutes} min`
  return h < 48 ? fmtCount(Math.round(h), 'hour') : fmtCount(Math.round(h / 24), 'day')
}

function fmtCount(count: number, noun: string): string {
  return `${count} ${count === 1 ? noun : `${noun}s`}`
}

function describeIdle(usage: UsageProviderSummary): string {
  if (usage.error === 'not_installed') return `${usage.label} is not installed.`
  if (usage.error === 'auth_required') return 'Not signed in.'
  if (usage.error === 'timeout') return 'The read timed out. Refresh to try again.'
  if (usage.error === 'parse_failed') return 'Druks could not read the /status output.'
  if (usage.error === 'crashed') return 'The read failed. See the Druks logs.'
  if (usage.error) return `Error: ${usage.error}`
  // A setup token names no email.
  if (!usage.providerEmail) return 'Druks cannot read the quota of a setup token.'
  return 'No reading yet. Refresh to get one.'
}
