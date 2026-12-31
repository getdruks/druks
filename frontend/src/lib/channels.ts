import { GitPullRequest, Hash, MessageCircle, Monitor, Phone, Plug, Users } from 'lucide-react'

export const CHANNELS = {
  web: { name: 'Web', icon: Monitor },
  slack: { name: 'Slack', icon: Hash },
  github: { name: 'GitHub', icon: GitPullRequest },
  whatsapp: { name: 'WhatsApp', icon: MessageCircle },
  call: { name: 'Phone', icon: Phone },
  msteams: { name: 'Microsoft Teams', icon: Users },
  mcp: { name: 'MCP', icon: Plug },
} as const

export type ChannelSource = keyof typeof CHANNELS
