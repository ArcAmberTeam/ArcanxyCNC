import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { EventEmitter, once } from 'node:events'
import { userInfo } from 'node:os'
import { test } from 'node:test'
import { MaintenanceTerminal } from './maintenance-terminal.js'

test('terminal requires the developer switch, valid dimensions and an unprivileged desktop', () => {
  const terminal = new MaintenanceTerminal(() => {})
  const id = randomUUID()
  assert.throws(() => terminal.open(id, 80, 24), /未启用/)
  terminal.setEnabled(true)
  assert.throws(() => terminal.open(id, 0, 24), /请求无效/)
  assert.throws(() => terminal.open('invalid', 80, 24), /请求无效/)
  if (process.getuid?.() === 0) assert.throws(() => terminal.open(id, 80, 24), /普通 Linux 桌面账户/)
})

test('the desktop user gets an interactive Bash PTY in their home without any appliance accounts', {
  skip: process.platform !== 'linux' || process.getuid?.() === 0,
  timeout: 10000,
}, async t => {
  const { uid, username, homedir } = userInfo()
  const id = randomUUID()
  const events = new EventEmitter()
  let output = ''
  const terminal = new MaintenanceTerminal(event => {
    if (event.kind === 'exit') events.emit('exit', event)
    else {
      output += event.text
      terminal.consumed(event.id, event.text.length)
    }
  })
  t.after(() => terminal.setEnabled(false))
  terminal.setEnabled(true)
  const exited = once(events, 'exit', { signal: t.signal })
  terminal.open(id, 120, 24)
  assert.throws(() => terminal.open(randomUUID(), 80, 24), /已有会话/)
  terminal.resize(id, 100, 30)
  terminal.input(id, 'printf "<%s|%s|%s|%s|%s|%s>\\n" "$UID" "$USER" "$HOME" "$PWD" "$SHELL" "$TERM"\r')
  terminal.input(id, '[[ -t 0 && -t 1 && $- == *i* && $(stty size) == "30 100" ]] && exit 0 || exit 1\r')
  const [result] = await exited
  assert.deepEqual(result, { id, kind: 'exit', code: 0 })
  assert.ok(output.includes(`<${uid}|${username}|${homedir}|${homedir}|/bin/bash|xterm-256color>`))
  assert.ok(output.includes(`@${username}:~$ `))
  assert.doesNotMatch(output, /Password:/i)
})
