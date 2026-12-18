import { contextBridge, ipcRenderer } from 'electron'
import type { AdminSudoBridge, AxisProfileBridge, ControlBridge, ControlState, JogRequest, ModelLibraryBridge, SystemBridge, TerminalBridge, TerminalEvent } from '../bridge.js' with { "resolution-mode": "import" }

const desktopPreview = process.argv.includes('--desktop-preview')
const stateListeners = new Set<(state: ControlState) => void>()
ipcRenderer.on('control:state', (_event, id: number, state: ControlState) => {
  try { stateListeners.forEach(listener => listener(state)) }
  finally { ipcRenderer.send('control:state-consumed', id) }
})
const bridge: ControlBridge = {
  getState: () => ipcRenderer.invoke('control:state'),
  handleLimit: (id, decision) => ipcRenderer.invoke('control:limit', id, decision),
  finishManualHome: decision => ipcRenderer.invoke('control:manual-home', decision),
  homeAll: (confirmed, revision) => ipcRenderer.invoke('control:home-all', confirmed, revision),
  setPower: enabled => ipcRenderer.invoke('control:power', enabled),
  setBlockDelete: enabled => ipcRenderer.invoke('control:block-delete', enabled),
  setFlood: enabled => ipcRenderer.invoke('control:flood', enabled),
  setSpindle: (direction, rpm) => ipcRenderer.invoke('control:spindle', direction, rpm),
  setFeedOverride: ratio => ipcRenderer.invoke('control:feed', ratio),
  startJog: (request: JogRequest) => ipcRenderer.invoke('control:start', request),
  stopJog: () => ipcRenderer.send('control:stop'),
  chooseProgram: () => ipcRenderer.invoke('control:choose-program'),
  startDemo: (revision, xyz, confirmed, fixture) => ipcRenderer.invoke('control:demo', revision, xyz, confirmed, fixture),
  stopDemo: () => ipcRenderer.invoke('control:demo-stop'),
  startModel: (name, revision, confirmed) => ipcRenderer.invoke('control:model', name, revision, confirmed),
  startCycle: file => ipcRenderer.invoke('control:cycle', file),
  emergencyStop: () => ipcRenderer.invoke('control:estop'),
  resetEmergencyStop: confirmed => ipcRenderer.invoke('control:estop-reset', confirmed),
  heartbeat: () => ipcRenderer.send('control:heartbeat'),
  onState(callback: (state: ControlState) => void) {
    stateListeners.add(callback)
    return () => { stateListeners.delete(callback) }
  },
}
if (!desktopPreview) contextBridge.exposeInMainWorld('cncControl', bridge)
const models: ModelLibraryBridge = {
  list: () => ipcRenderer.invoke('models:list'),
  read: (name, revision, file) => ipcRenderer.invoke('models:read', name, revision, file),
}
contextBridge.exposeInMainWorld('cncModels', models)
const systemBridge: SystemBridge = { getInfo: () => ipcRenderer.invoke('system:info') }
contextBridge.exposeInMainWorld('cncSystem', systemBridge)
const adminSudo: AdminSudoBridge = {
  maintenanceStatus: () => ipcRenderer.invoke('maintenance-account:status'),
  setMaintenanceEnabled: (enabled, password) => ipcRenderer.invoke('maintenance-account:set', enabled, password),
  status: () => ipcRenderer.invoke('admin-sudo:status'),
  needsSetup: () => ipcRenderer.invoke('admin-sudo:setup-required'),
  enroll: (maintenancePassword, password) => ipcRenderer.invoke('admin-sudo:enroll', maintenancePassword, password),
  setEnabled: (enabled, password) => ipcRenderer.invoke('admin-sudo:set', enabled, password),
}
if (!desktopPreview) contextBridge.exposeInMainWorld('cncAdminSudo', adminSudo)
const axisProfiles: AxisProfileBridge = {
  read: count => ipcRenderer.invoke('axis-profile:read', count),
  save: (count, revision, changes) => ipcRenderer.invoke('axis-profile:save', count, revision, changes),
  status: () => ipcRenderer.invoke('axis-profile:status'),
  request: count => ipcRenderer.invoke('axis-profile:request', count),
}
if (!desktopPreview) contextBridge.exposeInMainWorld('cncAxisProfiles', axisProfiles)

const terminal: TerminalBridge = {
  setEnabled: enabled => ipcRenderer.send('terminal:enabled', enabled),
  open: (id, columns, rows) => ipcRenderer.invoke('terminal:open', id, columns, rows),
  input: (id, text) => ipcRenderer.send('terminal:input', id, text),
  resize: (id, columns, rows) => ipcRenderer.send('terminal:resize', id, columns, rows),
  consumed: (id, length) => ipcRenderer.send('terminal:consumed', id, length),
  close: id => ipcRenderer.send('terminal:close', id),
  onEvent(callback) {
    const receive = (_event: Electron.IpcRendererEvent, message: TerminalEvent) => callback(message)
    ipcRenderer.on('terminal:event', receive)
    return () => ipcRenderer.removeListener('terminal:event', receive)
  },
}
contextBridge.exposeInMainWorld('cncTerminal', terminal)
