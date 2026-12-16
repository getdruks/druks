import type { ToolCall } from '@agentclientprotocol/sdk'

function fields(value: unknown): Record<string, unknown> {
  return typeof value === 'object' && value !== null ? value as Record<string, unknown> : {}
}

export function browserTool(call: ToolCall): string {
  const name = fields(call._meta?.claudeCode).toolName
  if (typeof name === 'string') return name
  if (call._meta?.is_mcp_tool_call) {
    const { server, tool } = fields(call.rawInput)
    return `${server}.${tool}`
  }
  return call.name ?? call.title
}

function decoded(value: unknown): unknown {
  if (typeof value !== 'string') return value
  try {
    return JSON.parse(value)
  } catch {
    return
  }
}

const pictureTools = /^(?:(?:mcp__(?:druks|browser)__|(?:druks|browser)[._]))?browser_(navigate|action|evaluate)$/
const filePath = /^\/api\/files\/[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$/

export function browserScreenshot(name: string, output: unknown) {
  const tool = pictureTools.exec(name)?.[1]
  if (!tool) return
  const result = decoded(output)
  const envelope = fields(result)
  const content = envelope.structuredContent ?? envelope.content ?? envelope.output ?? result
  const part = fields(Array.isArray(content) ? content[0] : content)
  const { screenshot, url, route } = fields(decoded(part.text ?? fields(part.content).text ?? content))
  if (typeof screenshot !== 'string' || !filePath.test(screenshot)) return
  let alt = 'Used the page'
  if (tool === 'navigate') {
    const page = typeof url === 'string' && URL.canParse(url) ? new URL(url) : null
    alt = page?.hostname ? `Opened ${page.hostname}${page.pathname}` : 'Opened the page'
  } else if (tool === 'evaluate') alt = 'Ran a script'
  else if (route === 'click') alt = 'Clicked'
  else if (route === 'type' || route === 'fill') alt = 'Typed'
  else if (route === 'scroll') alt = 'Scrolled'
  return { src: screenshot, alt }
}
