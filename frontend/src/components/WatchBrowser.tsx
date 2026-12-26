import { Link } from 'wouter'

import { useRecordings } from '../lib/recordings'

export function WatchBrowser(source: { conversationId: string } | { agentCallId: string }) {
  const { data } = useRecordings(source)
  return data?.filter((recording) => recording.isOpen).map((recording) => (
    <span className="br-watch" key={recording.id}>
      {'conversationId' in source && <><span className="chat-activity-dot" />{recording.site ?? 'A page'} is open in the agent's browser{recording.hasSharedLogins && ' with the shared logins'}</>}
      <Link className="druks-button druks-button--compact" href={`/browsers/recordings/${recording.id}`}>
        {'agentCallId' in source && recording.hasSharedLogins ? 'Watch the shared logins' : 'Watch'}
      </Link>
    </span>
  ))
}
