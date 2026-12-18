import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ManualController, type ControlTransport } from './manual-controller.js'
import { RemoteError } from './session.js'

const ready = () => ({
  connected: true, axes: ['X', 'Y', 'Z', 'B', 'C'], powered: true, estop: false,
  motionMode: 'world', linearUnits: 1, angularUnits: 1, commandState: 'idle',
  capabilities: { 'jog.start': true, 'machine.estop': true, 'machine.power': true },
  axisLimits: Object.fromEntries(['X', 'Y', 'Z', 'B', 'C'].map(name => [name, { maxVelocity: 'BC'.includes(name) ? 3 : 10 }])),
})

class Peer implements ControlTransport {
  connected = false
  snapshot = ready()
  requests: Array<{ method: string; params: Record<string, unknown> }> = []
  gate?: Promise<void>
  unknown = false
  private queue: Promise<unknown> = Promise.resolve()
  async connect() { this.connected = true }
  close() { this.connected = false }
  request(method: string, params: Record<string, unknown>, current = () => true) {
    const gate = this.gate
    const task = this.queue.then(async () => {
      if (gate) await gate
      if (!this.connected || !current()) throw new Error('Cancelled')
      this.requests.push({ method, params })
      if (method === 'command.execute') {
        if (this.unknown) { this.close(); throw new RemoteError('result_unknown', 'Unknown command outcome') }
        return { accepted: true, snapshot: structuredClone(this.snapshot) }
      }
      return structuredClone(this.snapshot)
    })
    this.queue = task.catch(() => {})
    return task
  }
}

async function setup() {
  const peer = new Peer()
  let time = 1000
  let focused = true
  const controller = new ManualController(peer, () => time, () => focused, () => {})
  controller.heartbeat()
  await controller.poll()
  return { peer, controller, advance: (ms: number) => { time += ms }, blur: () => { focused = false } }
}

test('linear and rotary feeds use their own machine units and explicit world axes', async () => {
  const { controller, peer } = await setup()
  peer.snapshot.linearUnits = 1 / 25.4
  peer.snapshot.angularUnits = 2
  await controller.poll()
  await controller.start({ axis: 'X', direction: -1, feedRate: 152.4 })
  await controller.stop()
  await controller.poll()
  await controller.start({ axis: 'B', direction: 1, feedRate: 60 })
  const starts = peer.requests.filter(item => item.params.action === 'jog.start')
  const x = starts[0].params.payload as Record<string, unknown>
  assert.ok(Math.abs(Number(x.velocity) - 0.1) < 1e-10)
  assert.equal(x.mode, 'world')
  assert.equal(x.direction, -1)
  assert.deepEqual(starts[1].params.payload, { axis: 'B', direction: 1, mode: 'world', velocity: 2, increment: 0 })
  await controller.stop()
})

test('missing axes, excessive speeds and malformed requests cannot send motion', async () => {
  const { controller, peer } = await setup()
  peer.snapshot.axes = ['X', 'Y', 'Z']
  await controller.poll()
  for (const request of [
    { axis: 'B', direction: 1, feedRate: 30 },
    { axis: 'X', direction: 1, feedRate: 601 },
    { axis: 'X', direction: true, feedRate: 10 },
    { axis: 'X', direction: 1, feedRate: Infinity },
    { axis: 'X', direction: 1, feedRate: 10, joint: 0 },
  ]) await assert.rejects(controller.start(request))
  assert.equal(peer.requests.filter(item => item.method === 'command.execute').length, 0)
})

test('XYZAC readback uses the enabled axes and native angular units until the snapshot expires', async () => {
  const { peer, controller, advance } = await setup()
  peer.snapshot.axes = ['X', 'Y', 'Z', 'A', 'C']
  peer.snapshot.angularUnits = 2
  Object.assign(peer.snapshot.axisLimits, { A: { min: -180, max: 180, maxVelocity: 2 } })
  await controller.poll()
  assert.equal(controller.state.activeAxes?.map(axis => axis.name).join(''), 'XYZAC')
  assert.deepEqual(controller.state.activeAxes?.find(axis => axis.name === 'A'), {
    name: 'A', unit: 'deg', min: -90, max: 90, maxFeed: 60,
  })
  assert.equal(controller.state.axes.B, undefined)
  await controller.start({ axis: 'A', direction: 1, feedRate: 30 })
  assert.deepEqual(peer.requests.at(-1)?.params.payload, { axis: 'A', direction: 1, mode: 'world', velocity: 1, increment: 0 })
  await controller.stop()
  advance(501)
  controller.watchdog()
  assert.equal(controller.state.activeAxes, null)
})

test('joint mode does not guess an axis to joint mapping or switch motion modes', async () => {
  const { controller, peer } = await setup()
  peer.snapshot.motionMode = 'joint'
  await controller.poll()
  await assert.rejects(controller.start({ axis: 'X', direction: 1, feedRate: 100 }))
  assert.equal(controller.state.canJog, false)
  assert.equal(peer.requests.filter(item => item.method === 'command.execute').length, 0)
})

test('unhomed joint jogging remains continuous while held and stops on release', async () => {
  const { controller, peer, advance } = await setup()
  Object.assign(peer.snapshot, {
    motionMode: 'joint', kinematicsModel: 'trivkins', jointCount: 3,
    axes: ['X', 'Y', 'Z'], jointMap: { X: [2], Y: [0], Z: [1] }, homed: [false, false, false],
  })
  await controller.poll()
  assert.equal(controller.state.canJog, true)
  assert.equal(controller.state.jogMode, 'joint')
  assert.equal(controller.state.canHomeAll, false)
  await controller.start({ axis: 'X', direction: -1, feedRate: 30 })
  assert.deepEqual(peer.requests.at(-1)?.params, {
    action: 'jog.start', payload: { axis: 'X', direction: -1, mode: 'joint', joint: 2, velocity: 0.5, increment: 0 },
  })
  await assert.rejects(controller.start({ axis: 'Y', direction: 1, feedRate: 30 }))
  for (let sample = 0; sample < 20; sample++) {
    advance(100)
    controller.heartbeat()
    await controller.poll()
    controller.watchdog()
    assert.equal(controller.state.jogging, true)
    assert.deepEqual(peer.requests.at(-1), { method: 'session.status', params: { jog_lease: true } })
  }
  assert.deepEqual(peer.requests.filter(item => item.method === 'command.execute').map(item => item.params.action), ['jog.start'])
  await controller.stop()
  await controller.poll()
  assert.equal(controller.state.jogging, false)
  assert.deepEqual(peer.requests.at(-1), { method: 'session.status', params: { jog_lease: false } })
  assert.deepEqual(peer.requests.filter(item => item.method === 'command.execute').map(item => item.params.action), ['jog.start', 'jog.stop'])
})

test('joint jogging refuses ambiguous, duplicate, missing and out-of-range mappings', async () => {
  for (const jointMap of [{ X: [0, 1] }, { X: [0], Y: [0] }, { X: [3] }, { X: [-1] }, { X: [0.5] }, { X: ['0'] }, {}]) {
    const { controller, peer } = await setup()
    Object.assign(peer.snapshot, { motionMode: 'joint', axes: ['X'], kinematicsModel: 'trivkins', jointCount: 3, jointMap })
    await controller.poll()
    await assert.rejects(controller.start({ axis: 'X', direction: 1, feedRate: 30 }))
    assert.equal(peer.requests.some(item => item.method === 'command.execute'), false)
  }
})

test('continuous joint feeds follow linear and rotary machine units', async () => {
  const { controller, peer } = await setup()
  Object.assign(peer.snapshot, { motionMode: 'joint', kinematicsModel: 'trivkins', jointCount: 2,
    axes: ['X', 'B'], jointMap: { X: [0], B: [1] }, linearUnits: 1 / 25.4, angularUnits: 2 })
  await controller.poll()
  await controller.start({ axis: 'X', direction: 1, feedRate: 30 })
  let payload = peer.requests.at(-1)?.params.payload as Record<string, unknown>
  assert.equal(payload.increment, 0)
  assert.ok(Math.abs(Number(payload.velocity) - 0.5 / 25.4) < 1e-12)
  await controller.stop()
  await controller.poll()
  await controller.start({ axis: 'B', direction: -1, feedRate: 30 })
  payload = peer.requests.at(-1)?.params.payload as Record<string, unknown>
  assert.equal(payload.increment, 0)
  assert.equal(payload.velocity, 1)
  await controller.stop()
})

test('changing the motion mode or joint mapping stops the existing jog', async () => {
  for (const change of [{ motionMode: 'world' }, { jointMap: { X: [1], Y: [0], Z: [2] } }]) {
    const { controller, peer } = await setup()
    Object.assign(peer.snapshot, { motionMode: 'joint', kinematicsModel: 'trivkins', jointCount: 3,
      axes: ['X', 'Y', 'Z'], jointMap: { X: [0], Y: [1], Z: [2] } })
    await controller.poll()
    await controller.start({ axis: 'X', direction: 1, feedRate: 30 })
    Object.assign(peer.snapshot, change)
    await controller.poll()
    await controller.stop()
    assert.equal(controller.state.jogging, false)
    assert.equal(peer.requests.filter(item => item.params.action === 'jog.stop').length, 1)
  }
})

test('block delete requires fresh idle feedback and explicit values, with no automatic retry', async () => {
  const { controller, peer, advance } = await setup()
  assert.equal(controller.state.blockDelete, null)
  await assert.rejects(controller.setBlockDelete(false))
  Object.assign(peer.snapshot, { blockDelete: true, busy: true, paused: false })
  Object.assign(peer.snapshot.capabilities, { 'program.block-delete': true })
  await controller.poll()
  await assert.rejects(controller.setBlockDelete(false))
  Object.assign(peer.snapshot, { busy: false, paused: true })
  await controller.poll()
  await assert.rejects(controller.setBlockDelete(false))
  Object.assign(peer.snapshot, { paused: false })
  await controller.poll()
  await assert.rejects(controller.setBlockDelete('false'))
  await assert.rejects(controller.setBlockDelete(true))
  peer.snapshot.commandState = 'sent'
  const pending = controller.setBlockDelete(false)
  await assert.rejects(controller.setBlockDelete(false), /等待/)
  await controller.poll()
  assert.equal(controller.state.blockDelete, true)
  Object.assign(peer.snapshot, { blockDelete: false, commandState: 'completed' })
  await controller.poll()
  await pending
  assert.equal(controller.state.blockDelete, false)
  peer.snapshot.commandState = 'sent'
  const stale = assert.rejects(controller.setBlockDelete(true), /过期/)
  await controller.poll()
  advance(501)
  controller.watchdog()
  await stale
  assert.equal(controller.state.blockDelete, null)
  assert.equal(controller.state.canSetBlockDelete, false)
  await controller.poll()
  assert.deepEqual(peer.requests.filter(x => x.method === 'command.execute').map(x => x.params),
    [false, true].map(enabled => ({ action: 'program.block-delete', payload: { enabled } })))
})

test('power control requires explicit fresh input and does not reset estop or home', async () => {
  const { controller, peer, advance } = await setup()
  peer.snapshot.powered = false
  await controller.poll()
  for (const invalid of [undefined, 'true', 1]) await assert.rejects(controller.setPower(invalid))
  await controller.setPower(true)
  assert.deepEqual(peer.requests.filter(item => item.method === 'command.execute').map(item => item.params), [
    { action: 'machine.power', payload: { enabled: true } },
  ])
  peer.snapshot.estop = true
  await controller.poll()
  await assert.rejects(controller.setPower(true))
  peer.snapshot.estop = false
  await controller.poll()
  advance(501)
  await assert.rejects(controller.setPower(true))
  controller.watchdog()
  assert.equal(controller.state.canSetPower, false)
  assert.equal(controller.state.powered, null)
})

test('release before a queued start is sent revokes it', async () => {
  const { controller, peer } = await setup()
  let release!: () => void
  peer.gate = new Promise<void>(resolve => { release = resolve })
  const start = controller.start({ axis: 'X', direction: 1, feedRate: 100 })
  const rejected = assert.rejects(start)
  const stopped = controller.stop()
  release()
  await Promise.all([rejected, stopped])
  assert.equal(peer.requests.some(item => item.params.action === 'jog.start'), false)
  assert.equal(controller.state.jogging, false)
})

test('loss of focus and expired heartbeat stop jogging without a new status poll', async () => {
  for (const condition of ['focus', 'heartbeat']) {
    const { controller, peer, advance, blur } = await setup()
    await controller.start({ axis: 'C', direction: -1, feedRate: 30 })
    if (condition === 'focus') blur()
    else advance(351)
    controller.watchdog()
    await controller.stop()
    assert.equal(controller.state.jogging, false)
    assert.equal(peer.requests.filter(item => item.params.action === 'jog.stop').length, 1)
    await controller.poll()
    assert.equal(peer.requests.at(-1)?.params.jog_lease, false)
  }
})

test('fresh renderer heartbeats cannot renew jogging with stale machine feedback', async () => {
  const { controller, peer, advance } = await setup()
  await controller.start({ axis: 'Z', direction: 1, feedRate: 100 })
  advance(501)
  controller.heartbeat()
  controller.watchdog()
  await controller.stop()
  assert.equal(controller.state.jogging, false)
  assert.ok(peer.requests.some(item => item.params.action === 'jog.stop'))
})

test('lost command acknowledgement is never replayed after reconnect', async () => {
  const { controller, peer, advance } = await setup()
  peer.unknown = true
  await assert.rejects(controller.start({ axis: 'X', direction: 1, feedRate: 100 }))
  assert.equal(controller.state.commandState, 'unknown')
  peer.unknown = false
  advance(1001)
  controller.heartbeat()
  await controller.poll()
  assert.equal(peer.requests.filter(item => item.params.action === 'jog.start').length, 1)
  assert.equal(controller.state.jogging, false)
  assert.equal(controller.state.error, 'Unknown command outcome')
  assert.equal(peer.requests.at(-1)?.params.jog_lease, false)
})

test('fixture homing and Orbit motion require independent reviews of the same configuration', async () => {
  const { controller, peer } = await setup()
  const point = [0, 0, 0]
  const fixture = { id: 'plastic-x180-y125-z-15-v1', bc: [0, 0] }
  const verify = async () => {}
  const commands = () => peer.requests.filter(x => x.method === 'command.execute').map(x => x.params)
  Object.assign(peer.snapshot, { actualPosition: Array(9).fill(0), orbitDemoFixture: true })
  Object.assign(peer.snapshot.capabilities, { 'machine.power-and-home': true })
  await controller.poll()
  await assert.rejects(controller.homeAll(false, verify))
  await assert.rejects(controller.homeAll(true, async () => { throw new Error('changed') }))
  await assert.rejects(controller.startDemo(verify, point, true, fixture))
  assert.deepEqual(commands(), [])
  await controller.homeAll(true, verify)
  Object.assign(peer.snapshot.capabilities, { 'program.orbit-demo': true })
  await controller.poll()
  await assert.rejects(controller.homeAll(true, verify))
  await assert.rejects(controller.startDemo(verify, point, true))
  await assert.rejects(controller.startDemo(verify, point, true, { ...fixture, id: 'other' }))
  await assert.rejects(controller.startDemo(verify, point, true, { ...fixture, bc: [0, 0.001] }))
  await assert.rejects(controller.startDemo(async () => {
    Object.assign(peer.snapshot, { orbitDemoFixture: false })
    await controller.poll()
  }, point, true, fixture))
  await assert.rejects(controller.startDemo(verify, point, true, fixture))
  assert.deepEqual(commands(), [{ action: 'machine.power-and-home', payload: { clearanceConfirmed: true } }])
  Object.assign(peer.snapshot, { orbitDemoFixture: true })
  await controller.poll()
  await controller.startDemo(verify, point, true, fixture)
  assert.deepEqual(commands().slice(1), [{
    action: 'program.orbit-demo', payload: { clearanceConfirmed: true, parkedXYZ: point, fixture: fixture.id },
  }])
})

test('fixture homing is cancelled if the screen loses focus or feedback expires during model verification', async () => {
  for (const reason of ['stale', 'blur', 'estop', 'configuration']) {
    const { controller, peer, advance, blur } = await setup()
    Object.assign(peer.snapshot, { orbitDemoFixture: true })
    Object.assign(peer.snapshot.capabilities, { 'machine.power-and-home': true })
    await controller.poll()
    await assert.rejects(controller.homeAll(true, async () => {
      if (reason === 'stale') { advance(501); controller.heartbeat() }
      if (reason === 'blur') blur()
      if (reason === 'estop') { peer.snapshot.estop = true; await controller.poll() }
      if (reason === 'configuration') { Object.assign(peer.snapshot, { orbitDemoFixture: false }); await controller.poll() }
    }))
    assert.equal(peer.requests.some(x => x.method === 'command.execute'), false)
  }
})

test('missing controller socket clears after a successful status read', async () => {
  const { controller, peer, advance } = await setup()
  peer.close()
  const connect = peer.connect.bind(peer)
  peer.connect = async () => { throw Object.assign(new Error('missing socket'), { code: 'ENOENT' }) }
  await controller.poll()
  assert.equal(controller.state.serviceConnected, false)
  assert.equal(controller.state.error, '正在等待本机控制服务启动')
  peer.connect = connect
  advance(1001)
  await controller.poll()
  assert.equal(controller.state.serviceConnected, true)
  assert.equal(controller.state.error, '')
  assert.ok(peer.requests.every(item => item.method === 'session.status'))
})

test('emergency stop asserts estop explicitly and never toggles it off', async () => {
  const { controller, peer } = await setup()
  await controller.emergencyStop()
  assert.deepEqual(peer.requests.at(-1)?.params, { action: 'machine.estop', payload: { enabled: true } })
})

test('reset requires confirmation and fresh estop feedback, and sends only once until readback', async () => {
  const { controller, peer, advance } = await setup()
  await assert.rejects(controller.resetEmergencyStop(true))
  peer.snapshot.estop = true
  await controller.poll()
  for (const missing of [false, undefined, 'true']) {
    await assert.rejects(controller.resetEmergencyStop(missing), /确认机床无异常/)
  }
  const pending = controller.resetEmergencyStop(true)
  await assert.rejects(controller.resetEmergencyStop(true), /正在等待/)
  await controller.poll()
  assert.equal(controller.state.estop, true)
  peer.snapshot.estop = false
  await controller.poll()
  await pending
  peer.snapshot.estop = true
  await controller.poll()
  advance(501)
  controller.heartbeat()
  await assert.rejects(controller.resetEmergencyStop(true))
  controller.watchdog()
  assert.equal(controller.state.estop, null)
  assert.deepEqual(peer.requests.filter(item => item.method === 'command.execute').map(item => item.params), [
    { action: 'machine.estop', payload: { enabled: false } },
  ])
})

test('a stale snapshot after reset reports unknown feedback without sending another command', async () => {
  const { controller, peer, advance } = await setup()
  peer.snapshot.estop = true
  await controller.poll()
  const rejection = assert.rejects(controller.resetEmergencyStop(true), /无法确认急停是否解除/)
  await controller.poll()
  advance(501)
  controller.watchdog()
  await rejection
  await controller.poll()
  assert.equal(peer.requests.filter(item => item.method === 'command.execute').length, 1)
})

test('closing the window releases the connection and never reconnects', async () => {
  const { controller, peer } = await setup()
  await controller.start({ axis: 'Y', direction: 1, feedRate: 100 })
  const count = peer.requests.length
  controller.close()
  await controller.poll()
  assert.equal(peer.connected, false)
  assert.equal(peer.requests.length, count)
})

test('only a wrapped C readout folds turns after applying work offsets', async () => {
  const { controller, peer } = await setup()
  const actualPosition = [0, 0, 0, 0, -30, -365, 0, 0, 0]
  Object.assign(peer.snapshot, {
    g5xIndex: 1, rotationXY: 0, actualPosition,
    g5xOffset: [0, 0, 0, 0, 0, 5, 0, 0, 0],
    toolOffset: Array(9).fill(0), g92Offset: Array(9).fill(0),
  })
  await controller.poll()
  assert.equal(controller.state.readings!.position.C, -370)
  Object.assign(peer.snapshot.axisLimits.C, { wrappedRotary: true })
  for (const [raw, displayed] of [[-365, 350], [725, 0], [765, 40]]) {
    actualPosition[5] = raw
    await controller.poll()
    assert.equal(controller.state.readings!.position.C, displayed)
    assert.equal(controller.state.readings!.position.B, -30)
  }
})

test('overview uses rotated work coordinates and sends explicit bounded settings only with fresh feedback', async () => {
  const { controller, peer, advance } = await setup()
  Object.assign(peer.snapshot, {
    g5xIndex: 2, rotationXY: 90, linearUnits: 2, angularUnits: 4,
    actualPosition: [16, 10, 12, 0, 20, 40, 0, 0, 0],
    g5xOffset: [4, 2, 4, 0, 0, 0, 0, 0, 0],
    toolOffset: [2, 2, 2, 0, 0, 0, 0, 0, 0],
    g92Offset: [2, 0, 0, 0, 4, 0, 0, 0, 0],
    flood: false, feedOverride: 1, feedOverrideMax: 1.5,
  })
  Object.assign(peer.snapshot.capabilities, { 'coolant.flood': true, 'override.feed': true })
  await controller.poll()
  const readings = controller.state.readings!
  assert.equal(readings.workSystem, 'G55')
  assert.ok(Math.abs(readings.position.X! - 2) < 1e-10)
  assert.equal(readings.position.Y, -5)
  assert.equal(readings.position.B, 4)
  await controller.setFlood(true)
  await controller.setFeedOverride(1.25)
  await assert.rejects(controller.setFeedOverride(1.51))
  advance(501)
  controller.watchdog()
  assert.equal(controller.state.readings, null)
  await assert.rejects(controller.setFlood(false))
  assert.deepEqual(peer.requests.filter(item => item.method === 'command.execute').map(item => item.params), [
    { action: 'coolant.flood', payload: { enabled: true } },
    { action: 'override.feed', payload: { value: 1.25 } },
  ])
})

test('spindle readback is independent of the target and commands use current limits and direction', async () => {
  const { controller, peer, advance } = await setup()
  Object.assign(peer.snapshot, { spindleSpeed: 800, spindleFeedbackRpm: 731, spindleDirection: 0, spindleMin: 100, spindleMax: 1000 })
  Object.assign(peer.snapshot.capabilities, { 'spindle.forward': true, 'spindle.reverse': true, 'spindle.stop': true })
  await controller.poll()
  assert.equal(controller.state.readings?.spindleRpm, 731)
  assert.equal(controller.state.readings?.spindleTarget, 800)
  await assert.rejects(controller.setSpindle(1, 1200))
  await assert.rejects(controller.setSpindle(-1, NaN))
  await controller.setSpindle(1, 900)
  Object.assign(peer.snapshot, { spindleDirection: 1, spindleFeedbackRpm: null })
  await controller.poll()
  assert.equal(controller.state.readings?.spindleRpm, null)
  await assert.rejects(controller.setSpindle(-1, 900))
  await controller.setSpindle(0)
  Object.assign(peer.snapshot, { spindleDirection: 0, spindleFeedbackRpm: 0 })
  await controller.poll()
  assert.equal(controller.state.readings?.spindleRpm, 0)
  await controller.setSpindle(-1, 700)
  advance(501)
  await assert.rejects(controller.setSpindle(1, 700))
  assert.deepEqual(peer.requests.filter(item => item.method === 'command.execute').map(item => item.params), [
    { action: 'spindle.forward', payload: { speed: 900 } }, { action: 'spindle.stop', payload: {} },
    { action: 'spindle.reverse', payload: { speed: 700 } },
  ])
})

test('manual home requires a fresh eligible joint session and an explicit decision', async () => {
  const { controller, peer, advance } = await setup()
  await assert.rejects(controller.finishManualHome('confirm'))
  Object.assign(peer.snapshot, {
    manualHomingAxes: ['B', 'C'], kinematicsModel: 'trivkins', jointCount: 5, motionMode: 'joint',
    jointMap: { X: [0], Y: [1], Z: [2], B: [3], C: [4] },
    capabilities: { ...peer.snapshot.capabilities, 'machine.manual-home-confirm': true, 'machine.manual-home-cancel': true },
  })
  await controller.poll()
  assert.deepEqual(controller.state.manualHomingAxes, ['B', 'C'])
  await assert.rejects(controller.finishManualHome(true))
  await assert.rejects(controller.start({ axis: 'X', direction: 1, feedRate: 15 }))
  await assert.rejects(controller.start({ axis: 'B', direction: 1, feedRate: 60 }))
  await controller.start({ axis: 'C', direction: -1, feedRate: 30 })
  assert.deepEqual(peer.requests.at(-1)?.params.payload, {
    axis: 'C', direction: -1, mode: 'joint', joint: 4, manualHoming: true, velocity: 0.5, increment: 0,
  })
  await assert.rejects(controller.finishManualHome('confirm'))
  await controller.stop()
  await controller.poll()
  await controller.finishManualHome('confirm')
  assert.deepEqual(peer.requests.at(-1)?.params, { action: 'machine.manual-home-confirm', payload: { confirmed: true } })
  advance(600)
  controller.watchdog()
  await assert.rejects(controller.finishManualHome('confirm'))
  assert.deepEqual(controller.state.manualHomingAxes, [])
})

test('the confirmed five-axis cycle starts only an already homed program after reset', async () => {
  const { controller, peer } = await setup()
  Object.assign(peer.snapshot, { file: 'part.ngc', estop: true })
  Object.assign(peer.snapshot.capabilities, { 'program.run-homed': true })
  await controller.poll()
  await assert.rejects(controller.startCycle('part.ngc'))
  peer.snapshot.estop = false
  await controller.poll()
  assert.equal(peer.requests.filter(item => item.method === 'command.execute').length, 0)
  await controller.startCycle('part.ngc')
  assert.deepEqual(peer.requests.at(-1)?.params, { action: 'program.run-homed', payload: { file: 'part.ngc' } })
})

test('limit decisions are bound to the current fault and cannot energize a stopped machine', async () => {
  const { controller, peer, advance } = await setup()
  const id = 'f'.repeat(32)
  const fault = { id, contacts: ['Y+'], active: true, context: 'idle', acknowledged: false,
    canRetreat: false, canResume: false, recovering: false, plan: null }
  Object.assign(peer.snapshot, { limitFault: fault, powered: false, estop: true })
  await controller.poll()
  assert.equal(controller.state.canJog, false)
  await assert.rejects(controller.handleLimit(id, 'retreat'))
  await assert.rejects(controller.handleLimit(id, 'resume'))
  await assert.rejects(controller.handleLimit('stale', 'acknowledge'))
  await controller.handleLimit(id, 'acknowledge')
  fault.context = 'program'
  await controller.poll()
  await assert.rejects(controller.handleLimit(id, 'resume'))
  await controller.handleLimit(id, 'abort')
  advance(600)
  controller.watchdog()
  await assert.rejects(controller.handleLimit(id, 'abort'))
  assert.deepEqual(peer.requests.filter(item => item.method === 'command.execute').map(item => item.params), [
    { action: 'limit.acknowledge', payload: { id } },
    { action: 'program.stop', payload: { limitId: id } },
  ])
})

test('model machining waits for the exact open receipt and rechecks the local revision', async () => {
  const { controller, peer } = await setup()
  const file = '/programs/3dlist/fixture/part.nc'
  Object.assign(peer.snapshot, { file: 'old.nc', commandState: 'sent' })
  Object.assign(peer.snapshot.capabilities, { 'file.open': true, 'program.home-and-run': true })
  await controller.poll()
  let checks = 0
  const resolve = async () => { checks++; return file }
  await assert.rejects(controller.startModel(resolve, false))
  const start = controller.startModel(resolve, true)
  await new Promise(done => setImmediate(done))
  assert.deepEqual(peer.requests.at(-1)?.params, { action: 'file.open', payload: { path: file } })
  await assert.rejects(controller.startModel(resolve, true))
  Object.assign(peer.snapshot, { file, commandState: 'completed' })
  await controller.poll()
  await start
  assert.equal(checks, 2)
  assert.deepEqual(peer.requests.at(-1)?.params, { action: 'program.home-and-run', payload: { file } })
})

test('different, stale, cancelled or replaced model loads never start a cycle', async () => {
  for (const scenario of ['wrong', 'stale', 'cancel', 'changed', 'unknown']) {
    const { controller, peer, advance } = await setup()
    Object.assign(peer.snapshot, { file: 'part.ngc', commandState: 'sent' })
    Object.assign(peer.snapshot.capabilities, { 'file.open': true, 'program.run-homed': true })
    await controller.poll()
    let calls = 0
    const result = assert.rejects(controller.startModel(async () => {
      if (++calls === 2 && scenario === 'changed') throw new Error('changed')
      return 'part.ngc'
    }, true))
    await new Promise(done => setImmediate(done))
    if (scenario === 'cancel') await controller.stop()
    if (scenario === 'stale') advance(600)
    Object.assign(peer.snapshot, { file: scenario === 'wrong' ? 'wrong' : 'part.ngc',
      commandState: scenario === 'unknown' ? 'unknown' : 'completed' })
    await controller.poll()
    await result
    assert.deepEqual(peer.requests.filter(x => x.method === 'command.execute').map(x => x.params.action), ['file.open'])
  }
})

test('Orbit needs a fresh confirmed position and renews only its own foreground lease', async () => {
  const { controller, peer, blur } = await setup()
  const point = [1, 2, 3]
  Object.assign(peer.snapshot, { actualPosition: [...point, 0, 0, 0, 0, 0, 0] })
  Object.assign(peer.snapshot.capabilities, { 'program.orbit-demo': true })
  await controller.poll()
  const verify = async () => {}
  await assert.rejects(controller.startDemo(verify, point, false))
  await assert.rejects(controller.startDemo(verify, [1, 2, 4], true))
  await assert.rejects(controller.startDemo(async () => { throw new Error('different') }, point, true))
  Object.assign(peer.snapshot, { orbitDemoActive: true })
  await controller.startDemo(verify, point, true)
  assert.deepEqual(peer.requests.filter(x => x.method === 'command.execute').map(x => x.params), [
    { action: 'program.orbit-demo', payload: { clearanceConfirmed: true, parkedXYZ: point } },
  ])
  await controller.poll()
  assert.equal(peer.requests.at(-1)?.params.jog_lease, true)
  blur()
  controller.watchdog()
  await controller.poll()
  assert.ok(peer.requests.some(x => x.params.action === 'program.stop'))
  assert.equal(peer.requests.at(-1)?.params.jog_lease, false)
})
