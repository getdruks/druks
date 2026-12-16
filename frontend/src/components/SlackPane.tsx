import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Info } from 'lucide-react'

import { api } from '../api/client'
import { Button } from './Control'
import { Tooltip } from './Tooltip'

/** The Slack workspace the bot answers in, the signed-in person's Slack account, the
 * automations that tagged the bot, and the channels that send the bot messages it ignores. */
export function SlackPane() {
  const queryClient = useQueryClient()
  const services = useQuery({ queryKey: ['services'], queryFn: api.services, staleTime: 60_000 })
  const connections = useQuery({ queryKey: ['connections'], queryFn: api.listConnections })
  const automations = useQuery({ queryKey: ['slackAutomations'], queryFn: api.slackAutomations })
  const unaddressedRooms = useQuery({
    queryKey: ['slackUnaddressedRooms'],
    queryFn: api.slackUnaddressedRooms,
  })
  const [isBusy, setIsBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const slack = services.data?.find((service) => service.slug === 'slack')
  const account = connections.data?.find(
    (connection) => connection.provider === 'slack' && !connection.revokedAt,
  )

  function disconnect(connectionId: string) {
    setIsBusy(true)
    setError(null)
    void api
      .disconnectConnection(connectionId)
      .then(() => queryClient.invalidateQueries({ queryKey: ['connections'] }))
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setIsBusy(false))
  }

  function changeAutomation(change: Promise<unknown>) {
    setIsBusy(true)
    setError(null)
    void change
      .then(() => queryClient.invalidateQueries({ queryKey: ['slackAutomations'] }))
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setIsBusy(false))
  }

  return (
    <div className="set-pane mcp-pane svc-pane">
      <header className="mcp-pane-head">
        <h2 className="mcp-pane-title">Slack</h2>
        <p className="mcp-pane-sub">
          Write to the bot in a direct message. Your agent answers there, with your tools.
        </p>
      </header>
      {(services.isPending || connections.isPending) && <p role="status">Loading Slack…</p>}
      {error && (
        <div className="mcp-error" role="alert">
          {error}
        </div>
      )}
      {slack && connections.isSuccess && (
        <div className="druks-panel svc-facts">
          <div className="svc-fact">
            <span className="svc-fact-key">Workspace</span>
            <span className="svc-fact-val">{slack.facts.team}</span>
          </div>
          <div className="svc-fact">
            <span className="svc-fact-key">Bot</span>
            <span className="svc-fact-val">{slack.facts.bot_name}</span>
          </div>
          <div className="svc-fact">
            <span className="svc-fact-key">Your account</span>
            <span className="svc-fact-val">
              {account ? (account.identity.name ?? account.identity.subject) : 'Not connected'}
            </span>
            <span className="svc-actions">
              {account ? (
                <button
                  className="druks-button druks-button--danger"
                  onClick={() => disconnect(account.id)}
                  disabled={isBusy}
                >
                  Disconnect
                </button>
              ) : (
                <a
                  className="druks-button druks-button--primary"
                  href={`/api/oauth/slack/connect?next=${encodeURIComponent(window.location.pathname)}`}
                >
                  Connect Slack
                </a>
              )}
            </span>
          </div>
        </div>
      )}
      {automations.data && automations.data.length > 0 && (
        <div className="set-group" data-setting="slack-automations">
          <span className="mcp-label">Automations</span>
          <span className="set-field-help">
            Each one is another app's bot or a workflow that tagged the bot in a room. The agent
            answers an accepted one on the default account.
          </span>
          <div className="druks-panel svc-facts">
            {automations.data.map((automation) => (
              <div className="svc-fact" key={automation.id}>
                <span className="svc-fact-key">{automation.name}</span>
                <span className="svc-fact-val">
                  {automation.isAccepted ? 'Accepted' : 'Waits for an admin'}
                </span>
                <span className="svc-actions">
                  {automation.isAccepted ? (
                    <Button
                      variant="danger"
                      onClick={() => changeAutomation(api.removeSlackAutomation(automation.id))}
                      disabled={isBusy}
                    >
                      Remove
                    </Button>
                  ) : (
                    <Button
                      variant="primary"
                      onClick={() => changeAutomation(api.acceptSlackAutomation(automation.id))}
                      disabled={isBusy}
                    >
                      Accept
                    </Button>
                  )}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}
      {unaddressedRooms.data && unaddressedRooms.data.length > 0 && (
        <div className="set-group" data-setting="slack-unaddressed-rooms">
          <span className="mcp-label">
            Messages the bot ignored{' '}
            <Tooltip label="Messages in the last 24 hours that did not tag the bot. A channel you can't see shows its Slack id.">
              <span role="img" aria-label="What this list shows" tabIndex={0}>
                <Info size={14} aria-hidden="true" />
              </span>
            </Tooltip>
          </span>
          <span className="set-field-help">
            Slack sends the bot every message in each channel that the bot is in. In the last 24
            hours, these channels sent messages that did not tag the bot, so the bot ignored them.
            If the bot does not need to be in a channel, remove it from that channel in Slack.
          </span>
          <div className="druks-panel svc-facts">
            {unaddressedRooms.data.map((room) => (
              <div className="svc-fact" key={room.id}>
                <span className="svc-fact-key">
                  {room.name ? `#${room.name}` : `Channel ${room.id}`}
                </span>
                <span className="svc-fact-val">
                  {room.count.toLocaleString()} {room.count === 1 ? 'message' : 'messages'}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
