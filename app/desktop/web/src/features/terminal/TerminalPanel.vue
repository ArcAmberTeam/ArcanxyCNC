<script setup lang="ts">
// Local desktop terminal in the main workspace.
import { inject, onBeforeUnmount, onMounted, ref } from 'vue'
import { Keyboard } from '@lucide/vue'
import { useEventListener } from '@vueuse/core'
import { Terminal } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import '@xterm/xterm/css/xterm.css'
import { Button } from '@/components/ui/button'
import { ScreenKeyboard, touchInput } from '@/components/ui/touch'
import { terminalUserRequiredMessage, type TerminalBridge } from '../../../bridge'

const props = defineProps<{ bridge?: TerminalBridge }>()
const terminalBackground = '#000000'
const host = ref<HTMLDivElement>()
const touch = inject(touchInput)
const keyboard = ref(false)
const status = ref(props.bridge ? '' : '终端未连接')
let screen: Terminal | undefined
let fit: FitAddon | undefined
let observer: ResizeObserver | undefined
let unsubscribe: (() => void) | undefined
let sessionId: string | undefined

const arcnOS = [
  '  ███                             █████    ██████',
  ' ██ ██                           ██   ██  ██     ',
  '██   ██ ██ ███   █████  ██ ███   ██   ██  ██     ',
  '███████ ███  ██ ██   ██ ███  ██  ██   ██   █████ ',
  '██   ██ ██      ██      ██   ██  ██   ██       ██',
  '██   ██ ██      ██   ██ ██   ██  ██   ██       ██',
  '██   ██ ██       █████  ██   ██   █████   ██████ ',
]

function welcome(cols: number, rows: number) {
  const logo = rows >= 12 && cols >= 52 ? arcnOS.join('\r\n') : 'ArcnOS'
  return '\x1b[1;97m' + logo + '\x1b[0m\r\n\r\n' +
    '\x1b[1;97mpa help\x1b[0m  ·  查看配置命令和快捷键\r\n\r\n'
}

function showKeyboard(show: boolean) {
  keyboard.value = show && !!sessionId
  screen?.focus()
}

function typeKey(key: string) {
  if (!screen || !sessionId) return
  const codes: Record<string, string> = { Enter: '\r', Backspace: '\x7f', Tab: '\t', Escape: '\x1b' }
  const arrows: Record<string, string> = { ArrowUp: 'A', ArrowDown: 'B', ArrowRight: 'C', ArrowLeft: 'D' }
  const prefix = screen.modes.applicationCursorKeysMode ? '\x1bO' : '\x1b['
  screen.input(arrows[key] ? prefix + arrows[key] : codes[key] ?? key)
}
useEventListener(window, 'blur', () => { keyboard.value = false })

async function connect() {
  const bridge = props.bridge
  if (!screen || !bridge || sessionId) return
  status.value = ''
  screen.reset()
  fit?.fit()
  screen.write(welcome(screen.cols, screen.rows))
  const id = crypto.randomUUID()
  sessionId = id
  try {
    await bridge.open(id, screen.cols, screen.rows)
    if (sessionId === id) screen?.focus()
  } catch (error) {
    if (sessionId !== id) return
    keyboard.value = false
    sessionId = undefined
    const message = error instanceof Error ? error.message : ''
    status.value = message.includes(terminalUserRequiredMessage) ? terminalUserRequiredMessage : '终端连接失败'
  }
}

onMounted(() => {
  const bridge = props.bridge
  if (!host.value || !bridge) return
  const terminal = new Terminal({
    cursorBlink: true, fontSize: 15, scrollback: 2000,
    fontFamily: 'ui-monospace, "DejaVu Sans Mono", monospace',
    theme: { background: terminalBackground, foreground: '#f0f0f1', cursor: '#f0f0f1' },
  })
  screen = terminal
  fit = new FitAddon()
  terminal.loadAddon(fit)
  terminal.open(host.value)
  terminal.attachCustomKeyEventHandler(event => {
    if (terminal.buffer.active.type !== 'alternate' || !event.ctrlKey || event.shiftKey || event.altKey || event.metaKey) return true
    const key = event.key.toLowerCase()
    if (key.length !== 1 || !' sdzycvtk'.includes(key)) return true
    event.preventDefault()
    if (event.type === 'keydown') terminal.input(key === ' ' ? '\x00' : String.fromCharCode(key.charCodeAt(0) - 96))
    return false
  })
  if (terminal.textarea) terminal.textarea.inputMode = 'none'
  terminal.onData(text => {
    if (!sessionId) return
    let offset = 0
    while (offset < text.length) {
      let end = Math.min(offset + 65536, text.length)
      const last = text.charCodeAt(end - 1)
      if (end < text.length && last >= 0xd800 && last <= 0xdbff) end--
      bridge.input(sessionId, text.slice(offset, end))
      offset = end
    }
  })
  terminal.onResize(({ cols, rows }) => { if (sessionId) bridge.resize(sessionId, cols, rows) })
  unsubscribe = bridge.onEvent(event => {
    if (event.id !== sessionId) return
    if (event.kind === 'data') {
      terminal.write(event.text, () => { if (sessionId === event.id) bridge.consumed(event.id, event.text.length) })
    } else {
      keyboard.value = false
      sessionId = undefined
      status.value = event.code === 0 ? '会话已结束' : '终端会话已中断'
    }
  })
  observer = new ResizeObserver(() => fit?.fit())
  observer.observe(host.value)
  void connect()
})

onBeforeUnmount(() => {
  if (sessionId) props.bridge?.close(sessionId)
  sessionId = undefined
  unsubscribe?.()
  observer?.disconnect()
  screen?.dispose()
})
</script>

<template>
  <div class="terminal-workspace">
    <header class="terminal-header">
      <h1>终端</h1>
      <Button v-if="bridge && status" variant="ghost" size="sm" class="h-6" @click="connect">重新连接</Button>
      <Button v-else-if="bridge" variant="ghost" type="button" class="keyboard-toggle" :aria-pressed="keyboard"
        @click="showKeyboard(!keyboard)"><Keyboard aria-hidden="true" />键盘</Button>
    </header>
    <section aria-label="系统终端" class="terminal-panel" @click.capture="touch && showKeyboard(true)">
      <div ref="host" class="min-h-0 min-w-0 flex-1" />
      <p v-if="status" role="status" class="pt-2 text-sm text-neutral-400">{{ status }}</p>
    </section>
    <ScreenKeyboard v-if="keyboard" class="mt-2" terminal @input="typeKey" @close="showKeyboard(false)" />
  </div>
</template>

<style scoped>
.terminal-workspace {
  display: flex;
  flex-direction: column;
  height: 100svh;
  padding: 18px 18px 18px 0;
}

.terminal-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 24px 22px;
}

.terminal-header h1 { font-size: 18px; font-weight: 600; letter-spacing: -0.03em; }
.keyboard-toggle { height: 42px; margin-block: -9px; }
.keyboard-toggle[aria-pressed=true] { color: var(--accent-foreground); background: var(--accent); }

.terminal-panel {
  flex: 1;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  padding: clamp(12px, 2vw, 20px);
  overflow: hidden;
  border-radius: 32px;
  background-color: v-bind(terminalBackground);
  color: #f0f0f1;
}
</style>
