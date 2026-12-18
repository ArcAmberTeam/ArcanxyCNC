import { jogAxes, offlineState, orbitFixture, type ControlState, type LimitFault, type JogAxis, type JogRequest } from '../bridge.js'
import { RemoteError } from './session.js'
import { activeAxisSettings, machineReadings } from './machine-readings.js'

export interface ControlTransport {
  readonly connected: boolean
  connect(): Promise<void>
  close(): void
  request(method: string, params: Record<string, unknown>, current?: () => boolean): Promise<Record<string, unknown>>
}

const positive = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value > 0
const record = (value: unknown): Record<string, unknown> => {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('控制服务返回了无效状态')
  return value as Record<string, unknown>
}

function readLimit(value: unknown): LimitFault | null {
  if (value == null) return null
  const fault = record(value)
  if (typeof fault.id !== 'string' || !/^[a-f0-9]{32}$/.test(fault.id)
    || !Array.isArray(fault.contacts) || !fault.contacts.length || fault.contacts.length > 32
    || !fault.contacts.every(pin => typeof pin === 'string' && /^(?:[XYZABCUVW]|J\d+)[+-]$/.test(pin))
    || !['idle', 'jog', 'program'].includes(String(fault.context))
    || ['active', 'acknowledged', 'canResume', 'canRetreat', 'recovering'].some(key => typeof fault[key] !== 'boolean')) {
    throw new Error('限位反馈无效')
  }
  if (fault.plan != null) {
    const plan = record(fault.plan)
    if (!['X', 'Y', 'Z'].includes(String(plan.axis)) || ![1, -1].includes(Number(plan.direction))
      || typeof plan.direction !== 'number' || fault.contacts.length !== 1
      || fault.contacts[0] !== String(plan.axis) + (plan.direction === 1 ? '-' : '+')
      || plan.speed !== (plan.axis === 'Z' ? 5 : 10) || plan.distance !== (plan.axis === 'Z' ? 10 : 20)) {
      throw new Error('退让目标无效')
    }
  }
  if ((fault.canResume && (fault.context !== 'program' || fault.active))
    || (fault.canRetreat && (fault.context !== 'jog' || fault.active || !fault.plan))) throw new Error('限位恢复状态无效')
  return fault as unknown as LimitFault
}

// Only explicit, one-to-one trivkins mappings can label a joint with an axis name.
function mappedJoint(snapshot: Record<string, unknown>, axis: JogAxis): number | undefined {
  const map = snapshot.jointMap
  if (snapshot.kinematicsModel !== 'trivkins' || !Number.isInteger(snapshot.jointCount)
    || Number(snapshot.jointCount) < 1 || Number(snapshot.jointCount) > 9
    || !map || typeof map !== 'object' || Array.isArray(map)) return
  const entries = map as Record<string, unknown>
  const selected = entries[axis]
  if (!Array.isArray(selected) || selected.length !== 1 || !Number.isInteger(selected[0])
    || selected[0] < 0 || selected[0] >= Number(snapshot.jointCount)) return
  const joint = selected[0] as number
  if (Object.values(entries).some(value => !Array.isArray(value))
    || Object.values(entries).flat().filter(value => value === joint).length !== 1) return
  return joint
}

//--------//
// BEGIN: ManualController
// Owns desktop jogging leases; the service remains the authority for machine interlocks.
export class ManualController {
  state = offlineState('正在连接本地控制服务')
  private snapshot: Record<string, unknown> = {}
  private sampledAt = -Infinity
  private heartbeatAt = -Infinity
  private generation = 0
  private held = false
  private starting = false
  private submittingHome = false
  private resetting = false
  private openingModel = false
  private demoLease = false
  private checkModelLoad?: () => void
  private checkResetFeedback?: () => void
  private changingBlockDelete = false
  private checkBlockDelete?: () => void
  private stopping?: Promise<void>
  private polling = false
  private localCommandError = ''
  private nextConnect = 0
  private closed = false
  private jogTarget?: { axis: JogAxis; mode: 'joint' | 'world'; joint?: number; units: number; manual: string; limitId?: string }

  constructor(
    private transport: ControlTransport,
    private now: () => number,
    private focused: () => boolean,
    private publish: (state: ControlState) => void,
  ) {}

  heartbeat() { if (!this.closed) this.heartbeatAt = this.now() }
  private fresh() { return !this.closed && this.focused() && this.now() - this.heartbeatAt < 350 }
  private emit() {
    if (!this.state.orbitDemoActive) this.demoLease = false
    this.checkModelLoad?.()
    this.checkResetFeedback?.()
    this.checkBlockDelete?.()
    this.publish({ ...this.state })
  }

  private update(value: unknown) {
    const data = record(value)
    if (typeof data.connected !== 'boolean' || !Array.isArray(data.axes)
      || !data.axes.every(axis => typeof axis === 'string' && /^[XYZABCUVW]$/.test(axis))) {
      throw new Error('控制服务返回了无效轴配置')
    }
    this.snapshot = data
    this.sampledAt = this.now()
    const capabilities = record(data.capabilities)
    const axes: ControlState['axes'] = {}
    const activeAxes = data.connected ? activeAxisSettings(data.axes, data) : null
    for (const axis of activeAxes ?? []) {
      const name = jogAxes.find(name => name === axis.name)
      if (name && axis.maxFeed !== null && (data.motionMode !== 'joint' || mappedJoint(data, name) !== undefined)) {
        const target = data.jogTargets && record(data.jogTargets)[name]
        const maxFeed = positive(target) && data.motionMode !== 'world' ? Math.min(30, axis.maxFeed) : axis.maxFeed
        axes[name] = { maxFeed, unit: axis.unit, ...(positive(target) ? { jogTarget: target } : {}) }
      }
    }
    const manual: JogAxis[] = []
    if (data.connected && data.manualHomingAxes !== undefined) {
      const list = data.manualHomingAxes
      if (!Array.isArray(list) || !['', 'C', 'BC'].includes(list.join(''))
        || !list.every(axis => (axis === 'B' || axis === 'C') && mappedJoint(data, axis) !== undefined && data.axes instanceof Array && data.axes.includes(axis))) {
        throw new Error('手动回零轴映射无效')
      }
      manual.push(...list)
    }
    const canFinish = manual.length > 0 && data.motionMode === 'joint' && data.powered === true
      && data.estop === false && !this.held && !this.starting && !this.stopping
    const limitFault = data.connected ? readLimit(data.limitFault) : null
    let reason = ''
    if (!data.connected) reason = '控制服务已连接，LinuxCNC 尚未就绪'
    else if (limitFault && !(this.held && this.jogTarget?.limitId === limitFault.id && limitFault.recovering)) reason = '请先处理限位故障'
    else if (data.estop !== false) reason = '机床处于急停状态'
    else if (data.powered !== true) reason = '机床尚未启动'
    else if (typeof data.homingMessage === 'string' && data.homingMessage && capabilities['jog.start'] !== true && !this.held) reason = data.homingMessage
    else if (data.motionMode !== 'world' && data.motionMode !== 'joint') reason = '机床运动模式未知'
    else if (!positive(data.linearUnits) || !positive(data.angularUnits)) reason = '机床单位信息不可用'
    else if (capabilities['jog.start'] !== true && !this.held) reason = '当前机床状态不允许点动'
    else if (!Object.keys(axes).length) reason = data.motionMode === 'joint'
      ? '机床未提供唯一的轴与关节映射及速度限制' : '机床未提供可用轴和速度限制'
    const commandError = data.commandState === 'error' || data.commandState === 'unknown'
      ? String(data.commandMessage || '控制命令结果异常，请检查机床状态') : ''
    const xyz = data.connected && data.motionMode === 'world' && Array.isArray(data.actualPosition)
      ? data.actualPosition.slice(0, 3) : []
    const parkedXYZ = xyz.length === 3 && xyz.every(Number.isFinite) ? xyz : null
    const fixture = data.orbitDemoFixture === true
    const bc = fixture && parkedXYZ && data.linearUnits === 1 && data.angularUnits === 1
      && Array.isArray(data.actualPosition) ? data.actualPosition.slice(4, 6) : []
    const parkedBC = bc.length === 2 && bc.every(Number.isFinite) ? bc : null
    this.state = {
      parkedXYZ, parkedBC, linearUnits: positive(data.linearUnits) ? data.linearUnits : null,
      blockDelete: data.connected && typeof data.blockDelete === 'boolean' ? data.blockDelete : null,
      canSetBlockDelete: data.connected && typeof data.blockDelete === 'boolean'
        && capabilities['program.block-delete'] === true && data.busy === false && data.paused === false
        && !this.held && !this.starting && !this.stopping && !limitFault && !manual.length && !data.orbitDemoActive,
      orbitDemoFixture: fixture,
      orbitDemoReady: data.connected && data.estop === false && data.powered === true
        && (fixture ? !!parkedBC : data.orbitDemoFixture === undefined || data.orbitDemoFixture === false)
        && !!parkedXYZ && positive(data.linearUnits) && !limitFault && capabilities['program.orbit-demo'] === true,
      orbitDemoActive: data.connected && data.orbitDemoActive === true,
      orbitDemoReason: typeof data.orbitDemoReason === 'string' ? data.orbitDemoReason : '',
      serviceConnected: true, connected: data.connected, limitFault, commissioningJog: data.commissioningJog === true,
      readings: machineReadings(data, capabilities),
      canJog: !reason && capabilities['jog.start'] === true && !this.held && !this.starting && !this.stopping,
      jogMode: data.connected && (data.motionMode === 'joint' || data.motionMode === 'world') ? data.motionMode : null,
      canSetPower: data.connected && capabilities['machine.power'] === true && !this.held && !this.starting && !this.stopping,
      powered: data.connected && typeof data.powered === 'boolean' ? data.powered : null,
      canHomeAll: data.connected && capabilities['machine.power-and-home'] === true && !this.held,
      homeReason: limitFault ? '请先处理限位故障' : [data.estop ? '急停中' : '',
        typeof data.homingMessage === 'string' && data.homingMessage ? data.homingMessage :
          !data.estop && data.powered && typeof data.homeAllUnavailableReason === 'string' ? data.homeAllUnavailableReason : '',
      ].filter(Boolean).join(' · '),
      manualHomingAxes: manual,
      canConfirmManualHome: canFinish && capabilities['machine.manual-home-confirm'] === true,
      canCancelManualHome: canFinish && capabilities['machine.manual-home-cancel'] === true,
      programFile: data.connected && typeof data.file === 'string' ? data.file : null,
      canLoadProgram: data.connected && capabilities['file.open'] === true,
      canStartCycle: data.connected && data.estop === false
        && (capabilities['program.home-and-run'] === true || capabilities['program.run-homed'] === true),
      canEstop: data.connected && capabilities['machine.estop'] === true,
      estop: data.connected && typeof data.estop === 'boolean' ? data.estop : null,
      jogging: this.held, activeAxes, axes, reason,
      error: commandError || this.localCommandError,
      commandState: typeof data.commandState === 'string' ? data.commandState : 'unknown',
    }
    this.emit()
    if (this.held && (reason || commandError || !this.sameJogTarget())) void this.stop()
  }

  private sameJogTarget() {
    const target = this.jogTarget
    return !!target && target.limitId === this.state.limitFault?.id && this.snapshot.motionMode === target.mode
      && this.state.manualHomingAxes.join('') === target.manual
      && (target.mode !== 'joint' || mappedJoint(this.snapshot, target.axis) === target.joint)
      && ('ABC'.includes(target.axis) ? this.snapshot.angularUnits : this.snapshot.linearUnits) === target.units
  }

  private disconnect(error: unknown) {
    this.generation++
    this.demoLease = false
    this.held = false
    this.jogTarget = undefined
    this.sampledAt = -Infinity
    this.transport.close()
    this.nextConnect = this.now() + 1000
    this.state = offlineState('本地控制服务未连接')
    if (error instanceof RemoteError && error.code === 'result_unknown') {
      this.localCommandError = error.message
      this.state.commandState = 'unknown'
    }
    const waiting = error instanceof Error && (error as NodeJS.ErrnoException).code === 'ENOENT'
    this.state.error = this.localCommandError || (waiting ? '正在等待本机控制服务启动' : error instanceof Error ? error.message : String(error))
    this.emit()
  }

  async poll() {
    if (this.closed || this.polling || (!this.transport.connected && this.now() < this.nextConnect)) return
    this.polling = true
    const generation = this.generation
    try {
      if (!this.transport.connected) await this.transport.connect()
      if (this.closed) { this.transport.close(); return }
      const renewing = () => this.held || (this.demoLease && this.state.orbitDemoActive)
      const renew = renewing() && this.fresh()
      const result = await this.transport.request('session.status', { jog_lease: renew },
        () => !this.closed && (!renew || (generation === this.generation && renewing() && this.fresh())))
      if (!this.closed) this.update(result)
    } catch (error) {
      if (!this.closed && (generation === this.generation || !this.transport.connected)) this.disconnect(error)
    } finally { this.polling = false }
  }

  // Runs independently of awaited socket requests and revokes unsent starts.
  watchdog() {
    if (this.closed) return
    if (this.demoLease && (!this.fresh() || this.now() - this.sampledAt >= 500)) {
      void this.stopDemo().catch(error => this.report(error))
    }
    if ((this.held || this.starting) && (!this.fresh() || this.now() - this.sampledAt >= 500)) {
      void this.stop()
    }
    if (this.now() - this.sampledAt >= 500 && (this.state.canEstop || this.state.estop !== null || this.state.canJog || this.state.canHomeAll || this.state.readings || this.state.programFile !== null)) {
      this.state = { ...this.state, blockDelete: null, canSetBlockDelete: false, orbitDemoReady: false, parkedXYZ: null, parkedBC: null, orbitDemoReason: '机床状态已过期', limitFault: null, homeReason: '机床状态已过期', manualHomingAxes: [], canConfirmManualHome: false, canCancelManualHome: false, readings: null, activeAxes: null, axes: {}, programFile: null, canLoadProgram: false, canStartCycle: false, canJog: false, jogMode: null, canSetPower: false, powered: null, canHomeAll: false, canEstop: false, estop: null, reason: '机床状态已过期，等待更新' }
      this.emit()
    }
  }

  async start(value: unknown) {
    const request = record(value)
    if (Object.keys(request).sort().join(',') !== 'axis,direction,feedRate'
      || !jogAxes.includes(request.axis as JogAxis) || ![-1, 1].includes(request.direction as number)
      || !positive(request.feedRate)) throw new Error('点动参数无效')
    const { axis, direction, feedRate } = request as unknown as JogRequest
    const manual = this.state.manualHomingAxes
    if (manual.length && (!manual.includes(axis) || feedRate > 30 || this.state.jogMode !== 'joint')) {
      throw new Error('手动回零仅允许指定轴低速点动')
    }
    const configured = this.state.axes[axis]
    if (!this.transport.connected || !this.state.canJog || this.starting || this.stopping || this.held
      || !configured || feedRate > configured.maxFeed || !this.fresh() || this.now() - this.sampledAt >= 500) {
      throw new Error(this.state.reason || '当前轴、速度或界面状态不允许点动')
    }
    const units = 'ABC'.includes(axis) ? this.snapshot.angularUnits : this.snapshot.linearUnits
    if (!positive(units)) throw new Error('机床单位信息不可用')
    const mode = this.snapshot.motionMode
    if (mode !== 'joint' && mode !== 'world') throw new Error('机床运动模式未知')
    const joint = mode === 'joint' ? mappedJoint(this.snapshot, axis) : undefined
    if (mode === 'joint' && joint === undefined) throw new Error('当前轴没有唯一的关节映射')
    await this.hold({ axis, mode, joint, units, manual: manual.join('') }, feedRate, {
      axis, direction, mode, ...(mode === 'joint' ? { joint } : {}),
      ...(manual.length ? { manualHoming: true } : {}),
      velocity: feedRate * units / 60, increment: 0,
    })
  }

  private async hold(target: NonNullable<ManualController['jogTarget']>, feedRate: number, payload: Record<string, unknown>) {
    const { axis } = target
    const generation = ++this.generation
    this.jogTarget = target
    this.held = true
    this.starting = true
    this.localCommandError = ''
    this.state = { ...this.state, canJog: false, canSetPower: false, canHomeAll: false, canConfirmManualHome: false, canCancelManualHome: false, jogging: true, error: '' }
    this.emit()
    try {
      const result = await this.transport.request('command.execute', {
        action: 'jog.start', payload,
      }, () => generation === this.generation && this.held && this.sameJogTarget() && this.fresh()
        && this.now() - this.sampledAt < 500 && feedRate <= (this.state.axes[axis]?.maxFeed ?? 0))
      this.accept(result)
      if (generation !== this.generation || !this.fresh()) await this.stop()
    } catch (error) {
      await this.stop()
      if (!this.transport.connected || error instanceof RemoteError && error.code === 'result_unknown') this.disconnect(error)
      else if (generation === this.generation - 1) this.report(error)
      throw error
    } finally { this.starting = false }
  }

  private accept(response: Record<string, unknown>) {
    if (typeof response.accepted !== 'boolean') throw new RemoteError('result_unknown', '命令结果未知，不会自动重发')
    try { this.update(response.snapshot) }
    catch { throw new RemoteError('result_unknown', '命令反馈无效，不会自动重发') }
    if (!response.accepted) throw new Error(String(this.snapshot.commandMessage || '控制服务拒绝了操作'))
  }

  private report(error: unknown) {
    this.localCommandError = error instanceof Error ? error.message : String(error)
    this.state = { ...this.state, error: this.localCommandError }
    this.emit()
  }

  stop(): Promise<void> {
    this.generation++
    if (this.demoLease) void this.stopDemo().catch(error => this.report(error))
    const needsStop = this.held || this.starting
    this.held = false
    this.jogTarget = undefined
    this.state = { ...this.state, jogging: false, canJog: false }
    this.emit()
    if (this.stopping) return this.stopping
    if (!needsStop || !this.transport.connected) return Promise.resolve()
    this.stopping = this.transport.request('command.execute', { action: 'jog.stop', payload: {} })
      .then(result => this.accept(result))
      .catch(error => this.disconnect(error))
      .finally(() => { this.stopping = undefined })
    return this.stopping
  }

  async emergencyStop() {
    if (!this.transport.connected || !this.state.canEstop) throw new Error('控制服务未就绪，无法发送急停')
    this.demoLease = false
    // Revocation is immediate; stopping and emergency-stop requests preserve socket ordering.
    void this.stop()
    try {
      this.accept(await this.transport.request('command.execute', { action: 'machine.estop', payload: { enabled: true } }))
    } catch (error) { this.disconnect(error); throw error }
  }

  async resetEmergencyStop(confirmed: unknown) {
    if (confirmed !== true) throw new Error('请先确认机床无异常')
    if (this.resetting) throw new Error('正在等待急停复位反馈')
    this.resetting = true
    try {
      await this.sendControl('machine.estop', { enabled: false },
        () => this.state.canEstop && this.state.estop === true)
      const deadline = this.now() + 12000
      await new Promise<void>((resolve, reject) => {
        this.checkResetFeedback = () => {
          if (this.closed || this.state.estop === null) reject(new Error('机床状态不可用，无法确认急停是否解除'))
          else if (!this.state.estop) resolve()
          else if (this.state.commandState === 'error' || this.state.commandState === 'unknown' || this.now() >= deadline) {
            reject(new Error('机床仍处于急停，请检查外部急停输入和当前机床配置。'))
          }
        }
        this.checkResetFeedback()
      })
    } finally {
      this.checkResetFeedback = undefined
      this.resetting = false
    }
  }

  get programDirectory() {
    return typeof this.snapshot.programPrefix === 'string' ? this.snapshot.programPrefix : undefined
  }

  async loadProgram(path: string) {
    if (this.openingModel) throw new Error('正在加载模型程序')
    // File selection returns from a native modal; the renderer heartbeat may have paused.
    const generation = this.generation
    const current = () => !this.closed && this.transport.connected && generation === this.generation
      && this.state.connected && !this.held && record(this.snapshot.capabilities)['file.open'] === true
    this.accept(await this.transport.request('command.execute', { action: 'file.open', payload: { path } }, current))
  }

  async startDemo(verify: () => Promise<void>, xyz: unknown, confirmed: unknown, fixture?: unknown) {
    if (confirmed !== true || !Array.isArray(xyz) || xyz.length !== 3 || !xyz.every(Number.isFinite)) {
      throw new Error('请先确认空载条件及停放位置')
    }
    const review = fixture === undefined ? undefined : record(fixture)
    const bc = review?.bc
    const generation = this.generation
    const current = () => generation === this.generation && this.state.orbitDemoReady
      && (this.state.orbitDemoFixture
        ? review?.id === orbitFixture && Array.isArray(bc) && bc.length === 2
          && this.state.parkedBC?.every((value, i) => value === bc[i]) === true && this.state.canEstop
        : review === undefined)
      && !this.state.orbitDemoActive && !this.held && this.fresh() && this.now() - this.sampledAt < 500
      && this.state.parkedXYZ?.every((value, i) => value === xyz[i]) === true
    if (this.openingModel || !current()) throw new Error('请重新核对机床位置与空载条件')
    this.openingModel = true
    try {
      await verify()
      const payload = { clearanceConfirmed: true, parkedXYZ: xyz, ...(review ? { fixture: orbitFixture } : {}) }
      await this.sendControl('program.orbit-demo', payload, current)
      this.demoLease = generation === this.generation && this.fresh() && this.state.orbitDemoActive
    } finally { this.openingModel = false }
  }

  async stopDemo() {
    this.demoLease = false
    if (!this.state.orbitDemoActive) return
    const active = () => this.transport.connected && this.state.orbitDemoActive
    this.accept(await this.transport.request('command.execute', { action: 'program.stop', payload: {} }, active))
  }

  async startModel(resolveProgram: () => Promise<string>, confirmed: unknown) {
    if (confirmed !== true || this.openingModel) throw new Error('请确认加工或等待上次请求完成')
    const generation = this.generation
    const deadline = this.now() + 10000
    const current = () => generation === this.generation && this.transport.connected && this.fresh()
      && this.now() < deadline && this.now() - this.sampledAt < 500 && this.state.connected
      && this.state.estop === false && !this.state.limitFault && !this.state.manualHomingAxes.length
      && !this.held && !this.starting && !this.stopping
    this.openingModel = true
    try {
      const path = await resolveProgram()
      await this.sendControl('file.open', { path }, () => current() && this.state.canLoadProgram)
      // Acceptance only schedules program_open. Require a fresh, completed load of this exact file.
      await new Promise<void>((resolve, reject) => {
        this.checkModelLoad = () => {
          if (!current()) reject(new Error('机床状态已变化或加载超时，已取消启动'))
          else if (this.state.commandState === 'completed' && this.state.programFile === path) resolve()
          else if (!['pending', 'sent'].includes(this.state.commandState)) {
            reject(new Error(this.state.error || '未确认加载所选程序，已取消启动'))
          }
        }
        this.checkModelLoad()
      })
      this.checkModelLoad = undefined
      if (await resolveProgram() !== path || !current() || this.state.commandState !== 'completed'
        || this.state.programFile !== path) throw new Error('加工程序或机床状态已变化，请重新确认')
      if (!this.state.canStartCycle) throw new Error(this.state.homeReason || '当前方案不能启动，请检查机床状态及手动回零要求')
      await this.runCycle(path, current)
    } finally {
      this.checkModelLoad = undefined
      this.openingModel = false
    }
  }

  async startCycle(file: unknown) {
    if (this.openingModel) throw new Error('正在加载模型程序')
    return this.runCycle(file, () => true)
  }

  private async runCycle(file: unknown, current: () => boolean) {
    if (typeof file !== 'string' || !file) throw new Error('请先选择加工程序')
    const action = record(this.snapshot.capabilities)['program.run-homed'] === true ? 'program.run-homed' : 'program.home-and-run'
    await this.sendControl(action, { file },
      () => current() && this.state.canStartCycle && this.state.programFile === file && record(this.snapshot.capabilities)[action] === true)
  }

  async homeAll(confirmed: unknown, verifyOrbit?: () => Promise<void>) {
    if (confirmed !== true) throw new Error('请先确认回零路径无遮挡')
    if (this.submittingHome) throw new Error('回零请求正在提交')
    const generation = this.generation
    const available = () => this.state.canHomeAll && !this.starting && !this.stopping
      && (!verifyOrbit || (generation === this.generation && this.state.orbitDemoFixture
        && !this.state.orbitDemoActive && !this.state.orbitDemoReady && this.state.estop === false && this.state.canEstop
        && !this.state.limitFault && !this.state.manualHomingAxes.length && this.fresh() && this.now() - this.sampledAt < 500))
    this.submittingHome = true
    try {
      if (verifyOrbit) {
        if (!available()) throw new Error('请重新确认演示机型和回零条件')
        await verifyOrbit()
      }
      await this.sendControl('machine.power-and-home', { clearanceConfirmed: true }, available)
    } finally { this.submittingHome = false }
  }

  async handleLimit(id: unknown, decision: unknown) {
    const fault = this.state.limitFault
    if (!fault || fault.id !== id || fault.acknowledged || !this.transport.connected) throw new Error('限位状态已变化')
    const current = () => this.state.limitFault?.id === id && this.state.limitFault?.acknowledged === false
    if (decision === 'abort' && fault.context === 'program') {
      await this.sendControl('program.stop', { limitId: id }, current)
    } else if (decision === 'resume' && fault.context === 'program') {
      await this.sendControl('program.resume', { limitId: id }, () => current() && this.state.limitFault?.canResume === true)
    } else if (decision === 'acknowledge' && fault.context !== 'program') {
      await this.sendControl('limit.acknowledge', { id }, current)
    } else if (decision === 'retreat' && fault.canRetreat && fault.plan && this.state.jogMode === 'world'
      && this.state.powered && this.state.estop === false && this.snapshot.linearUnits === 1
      && !this.held && !this.starting && !this.stopping && this.fresh() && this.now() - this.sampledAt < 500) {
      await this.hold({ axis: fault.plan.axis, mode: 'world', units: 1, manual: '', limitId: fault.id },
        fault.plan.speed * 60, { limitId: fault.id })
    } else throw new Error('限位恢复条件不满足')
  }

  async finishManualHome(decision: unknown) {
    if (decision !== 'confirm' && decision !== 'cancel') throw new Error('手动回零操作无效')
    if (this.submittingHome) throw new Error('回零请求正在提交')
    this.submittingHome = true
    try {
      const axes = this.state.manualHomingAxes.join('')
      const confirm = decision === 'confirm'
      await this.sendControl(confirm ? 'machine.manual-home-confirm' : 'machine.manual-home-cancel',
        confirm ? { confirmed: true } : {},
        () => !!axes && axes === this.state.manualHomingAxes.join('') && !this.starting && !this.stopping
          && (confirm ? this.state.canConfirmManualHome : this.state.canCancelManualHome))
    } finally { this.submittingHome = false }
  }

  async setSpindle(direction: unknown, rpm?: unknown) {
    if (direction === 0 && rpm === undefined) {
      await this.sendControl('spindle.stop', {}, () => this.state.readings?.canStopSpindle === true)
      return
    }
    if ((direction !== 1 && direction !== -1) || !positive(rpm)) throw new Error('主轴方向或转速无效')
    await this.sendControl(direction === 1 ? 'spindle.forward' : 'spindle.reverse', { speed: rpm }, () => {
      const readings = this.state.readings
      return !!readings && (direction === 1 ? readings.canForward : readings.canReverse)
        && (readings.spindleMin === null || rpm >= readings.spindleMin)
        && (readings.spindleMax === null || rpm <= readings.spindleMax)
    })
  }

  async setFlood(enabled: unknown) {
    if (typeof enabled !== 'boolean') throw new Error('冷却开关参数无效')
    await this.sendControl('coolant.flood', { enabled }, () => this.state.readings?.canSetFlood === true)
  }

  async setBlockDelete(enabled: unknown) {
    if (typeof enabled !== 'boolean') throw new Error('程序段跳过参数无效')
    if (this.changingBlockDelete) throw new Error('正在等待程序段跳过状态反馈')
    this.changingBlockDelete = true
    try {
      await this.sendControl('program.block-delete', { enabled }, () => this.state.canSetBlockDelete
        && this.state.blockDelete === !enabled && !this.openingModel && !this.submittingHome)
      const deadline = this.now() + 12000
      await new Promise<void>((resolve, reject) => {
        this.checkBlockDelete = () => {
          if (this.closed || this.state.blockDelete === null) {
            reject(new Error('机床状态已过期，无法确认程序段跳过设置'))
          } else if (this.state.commandState === 'completed' && this.state.blockDelete === enabled) {
            resolve()
          } else if (this.now() >= deadline || !['pending', 'sent'].includes(this.state.commandState)) {
            reject(new Error(this.state.error || '机床未确认程序段跳过设置'))
          }
        }
        this.checkBlockDelete()
      })
    } finally {
      this.checkBlockDelete = undefined
      this.changingBlockDelete = false
    }
  }

  async setPower(enabled: unknown) {
    if (typeof enabled !== 'boolean') throw new Error('使能参数无效')
    await this.sendControl('machine.power', { enabled }, () => this.state.canSetPower
      && this.state.powered !== null && this.state.powered !== enabled
      && (!enabled || this.state.estop === false))
  }

  async setFeedOverride(value: unknown) {
    if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) throw new Error('进给倍率无效')
    await this.sendControl('override.feed', { value }, () => {
      const readings = this.state.readings
      return !!readings?.canSetFeed && readings.feedMax !== null && value <= readings.feedMax
    })
  }

  private async sendControl(action: 'program.block-delete' | 'program.orbit-demo' | 'file.open' | 'limit.acknowledge' | 'program.stop' | 'program.resume' | 'machine.manual-home-confirm' | 'machine.manual-home-cancel' | 'machine.estop' | 'machine.power' | 'machine.power-and-home' | 'program.home-and-run' | 'program.run-homed' | 'coolant.flood' | 'override.feed' | 'spindle.forward' | 'spindle.reverse' | 'spindle.stop', payload: Record<string, unknown>, allowed: () => boolean) {
    const generation = this.generation
    const current = () => this.transport.connected && this.fresh() && this.now() - this.sampledAt < 500
      && (action === 'spindle.stop' || (generation === this.generation && !this.held)) && allowed()
    if (!current()) throw new Error('当前机床状态不允许此操作')
    try {
      this.accept(await this.transport.request('command.execute', { action, payload }, current))
    } catch (error) {
      if (!this.transport.connected || error instanceof RemoteError && error.code === 'result_unknown') this.disconnect(error)
      throw error
    }
  }

  close() {
    this.closed = true
    this.checkBlockDelete?.()
    this.checkModelLoad?.()
    this.checkResetFeedback?.()
    this.generation++
    this.held = false
    this.jogTarget = undefined
    this.heartbeatAt = -Infinity
    this.transport.close()
  }
}
// END: ManualController
//--------//
