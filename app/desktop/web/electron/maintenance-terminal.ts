// Local interactive shell running as the desktop user.
import { createRequire } from 'node:module'
import { userInfo } from 'node:os'
import type { IPty } from 'node-pty'
import { terminalUserRequiredMessage, type TerminalEvent } from '../bridge.js'

const require = createRequire(import.meta.url)
const shell = '/bin/bash'
const highWater = 128 * 1024
const lowWater = 32 * 1024

function validSize(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value > 0 && value <= 2048
}

//--------//
// BEGIN: MaintenanceTerminal
export class MaintenanceTerminal {
  private enabled = false
  private session?: { id: string; pty: IPty; outstanding: number; paused: boolean }

  constructor(private readonly emit: (message: TerminalEvent) => void) {}

  setEnabled(enabled: unknown) {
    this.enabled = enabled === true
    if (!this.enabled && this.session) {
      const id = this.session.id
      this.close(id)
      this.emit({ id, kind: 'exit', code: 1 })
    }
  }

  open(id: unknown, cols: unknown, rows: unknown) {
    if (!this.enabled || this.session) throw new Error('终端未启用或已有会话')
    if (typeof id !== 'string' || !/^[a-f0-9-]{36}$/.test(id) || !validSize(cols) || !validSize(rows)) {
      throw new Error('终端请求无效')
    }
    const uid = process.getuid?.()
    if (process.platform !== 'linux' || !uid || process.geteuid?.() !== uid
        || process.getegid?.() !== process.getgid?.()) {
      throw new Error(terminalUserRequiredMessage)
    }

    // Keep desktop session access without inheriting Electron or machine startup variables.
    const { username, homedir } = userInfo()
    const env: Record<string, string> = {
      HOME: homedir, USER: username, LOGNAME: username, SHELL: shell,
      PATH: '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin',
      LANG: process.env.LANG || 'C.UTF-8',
      // Apply the kiosk prompt after Bash has loaded the user's interactive setup.
      PROMPT_COMMAND: "PS1='\\h@\\u:\\w\\$ '; unset PROMPT_COMMAND",
    }
    for (const key of ['DISPLAY', 'WAYLAND_DISPLAY', 'XAUTHORITY', 'XDG_RUNTIME_DIR',
      'XDG_SESSION_TYPE', 'XDG_CACHE_HOME', 'DBUS_SESSION_BUS_ADDRESS']) {
      const value = process.env[key]
      if (value) env[key] = value
    }
    const native = require('node-pty') as typeof import('node-pty')
    const pty = native.spawn(shell, ['-i'], { cols, rows, cwd: homedir, name: 'xterm-256color', env })
    const session = { id, pty, outstanding: 0, paused: false }
    this.session = session
    pty.onData(text => {
      if (this.session !== session) return
      session.outstanding += text.length
      if (!session.paused && session.outstanding >= highWater) {
        pty.pause()
        session.paused = true
      }
      this.emit({ id, kind: 'data', text })
    })
    pty.onExit(({ exitCode }) => {
      if (this.session !== session) return
      this.session = undefined
      this.emit({ id, kind: 'exit', code: exitCode })
    })
  }

  input(id: unknown, text: unknown) {
    const session = this.session
    if (session && session.id === id && typeof text === 'string' && text.length <= 65536) session.pty.write(text)
  }

  resize(id: unknown, cols: unknown, rows: unknown) {
    const session = this.session
    if (!session || session.id !== id || !validSize(cols) || !validSize(rows)) return
    try {
      session.pty.resize(cols, rows)
    } catch {
      // The PTY can close before node-pty delivers its exit notification.
      this.close(id)
      this.emit({ id: session.id, kind: 'exit', code: 1 })
    }
  }

  consumed(id: unknown, length: unknown) {
    const session = this.session
    if (!session || session.id !== id || typeof length !== 'number' || !Number.isInteger(length)
        || length <= 0 || length > session.outstanding) return
    session.outstanding -= length
    if (session.paused && session.outstanding <= lowWater) {
      session.paused = false
      session.pty.resume()
    }
  }

  close(id: unknown) {
    const session = this.session
    if (!session || session.id !== id) return
    this.session = undefined
    if (session.paused) session.pty.resume()
    session.pty.kill('SIGHUP')
  }
}
// END: MaintenanceTerminal
//--------//
