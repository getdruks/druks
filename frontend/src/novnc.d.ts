declare module '@novnc/novnc' {
  export default class RFB extends EventTarget {
    constructor(target: HTMLElement, urlOrChannel: string | WebSocket)
    viewOnly: boolean
    scaleViewport: boolean
    resizeSession: boolean
    disconnect(): void
  }
}
