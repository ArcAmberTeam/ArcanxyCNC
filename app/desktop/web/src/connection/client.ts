import { onMounted, onUnmounted, readonly, shallowRef } from 'vue'
import { offlineState, type ControlBridge, type LimitDecision, type JogRequest } from '../../bridge'

declare global {
  interface Window { cncControl?: ControlBridge }
}

export function useControllerConnection() {
  const state = shallowRef(offlineState('机床未连接'))
  const error = shallowRef('')
  const submittingHome = shallowRef(false)
  const bridge = window.cncControl
  let unsubscribe: (() => void) | undefined
  let timer: ReturnType<typeof setInterval> | undefined
  let mounted = false
  let received = false
  function stop() { bridge?.stopJog() }
  function heartbeat() {
    if (document.visibilityState === 'visible' && document.hasFocus()) bridge?.heartbeat()
  }
  function hidden() { if (document.visibilityState !== 'visible') stop() }
  async function start(request: JogRequest) {
    if (!bridge) return
    error.value = ''
    try { bridge.heartbeat(); await bridge.startJog(request) }
    catch (problem) { stop(); error.value = problem instanceof Error ? problem.message : String(problem) }
  }
  async function chooseProgram() {
    if (!bridge) throw new Error('请在机床桌面端选择加工程序')
    await bridge.chooseProgram()
  }
  const startDemo: ControlBridge['startDemo'] = async (revision, xyz, confirmed, fixture) => {
    if (!bridge) throw new Error('控制服务未连接')
    bridge.heartbeat()
    await bridge.startDemo(revision, [...xyz], confirmed, fixture)
  }
  async function stopDemo() {
    if (!bridge) throw new Error('控制服务未连接')
    await bridge.stopDemo()
  }
  async function startModel(name: string, revision: string, confirmed: true) {
    if (!bridge) throw new Error('控制服务未连接')
    bridge.heartbeat()
    await bridge.startModel(name, revision, confirmed)
  }
  async function startCycle() {
    if (!bridge || state.value.programFile === '') throw new Error('请先选择加工程序')
    if (!state.value.programFile) throw new Error('机床状态未知，请检查控制服务连接')
    bridge.heartbeat()
    await bridge.startCycle(state.value.programFile)
  }
  async function emergencyStop() {
    if (!bridge) throw new Error('控制服务未连接')
    await bridge.emergencyStop()
  }
  async function setBlockDelete(enabled: boolean) {
    if (!bridge || !state.value.canSetBlockDelete) throw new Error('请在机床空闲时更改程序段跳过')
    bridge.heartbeat()
    await bridge.setBlockDelete(enabled)
  }
  async function resetEmergencyStop(confirmed: true) {
    if (!bridge) throw new Error('控制服务未连接')
    bridge.heartbeat()
    await bridge.resetEmergencyStop(confirmed)
  }
  async function homeAll(confirmed: true, orbitRevision?: string) {
    if (!bridge || !state.value.canHomeAll || submittingHome.value) {
      if (orbitRevision !== undefined) throw new Error('当前无法提交回零请求')
      return
    }
    submittingHome.value = true
    error.value = ''
    try { bridge.heartbeat(); await bridge.homeAll(confirmed, orbitRevision) }
    catch (problem) {
      if (orbitRevision !== undefined) throw problem
      error.value = problem instanceof Error ? problem.message : String(problem)
    }
    finally { submittingHome.value = false }
  }
  async function handleLimit(id: string, decision: LimitDecision) {
    if (!bridge || state.value.limitFault?.id !== id) return
    error.value = ''
    bridge.heartbeat()
    try { await bridge.handleLimit(id, decision) }
    catch (problem) {
      if (decision === 'retreat') stop()
      error.value = problem instanceof Error ? problem.message : String(problem)
    }
  }
  async function finishManualHome(decision: 'confirm' | 'cancel') {
    if (!bridge || submittingHome.value) return
    submittingHome.value = true
    error.value = ''
    try { bridge.heartbeat(); await bridge.finishManualHome(decision) }
    catch (problem) { error.value = problem instanceof Error ? problem.message : String(problem) }
    finally { submittingHome.value = false }
  }
  async function setMachineControl(setting: 'flood' | 'feed' | 'power', value: boolean | number) {
    if (!bridge) return
    error.value = ''
    try {
      bridge.heartbeat()
      if (setting === 'power' && typeof value === 'boolean') await bridge.setPower(value)
      if (setting === 'flood' && typeof value === 'boolean') await bridge.setFlood(value)
      if (setting === 'feed' && typeof value === 'number') await bridge.setFeedOverride(value)
    } catch (problem) { error.value = problem instanceof Error ? problem.message : String(problem) }
  }
  async function setSpindle(direction: -1 | 0 | 1, rpm?: number) {
    if (!bridge) return
    error.value = ''
    try { bridge.heartbeat(); await bridge.setSpindle(direction, rpm) }
    catch (problem) { error.value = problem instanceof Error ? problem.message : String(problem) }
  }
  onMounted(() => {
    mounted = true
    if (!bridge) return
    unsubscribe = bridge.onState(value => { received = true; state.value = value })
    void bridge.getState().then(value => { if (mounted && !received) state.value = value })
      .catch(problem => { if (mounted) error.value = String(problem) })
    window.addEventListener('blur', stop)
    window.addEventListener('pagehide', stop)
    document.addEventListener('visibilitychange', hidden)
    heartbeat()
    timer = setInterval(heartbeat, 100)
  })
  onUnmounted(() => {
    mounted = false
    stop()
    if (timer) clearInterval(timer)
    unsubscribe?.()
    window.removeEventListener('blur', stop)
    window.removeEventListener('pagehide', stop)
    document.removeEventListener('visibilitychange', hidden)
  })
  return { state: readonly(state), error: readonly(error), start, stop, chooseProgram, startDemo, stopDemo, startModel, startCycle, emergencyStop, resetEmergencyStop,
    setBlockDelete, setMachineControl, setSpindle, homeAll, handleLimit, finishManualHome, submittingHome: readonly(submittingHome), axisProfiles: window.cncAxisProfiles }
}
