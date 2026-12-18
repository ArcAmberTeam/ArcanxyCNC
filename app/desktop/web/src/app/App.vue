<script setup lang="ts">
import { computed, defineAsyncComponent, ref, watch } from 'vue'
import { Button } from '@/components/ui/button'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogTitle } from '@/components/ui/dialog'
import { WorkspacePage } from '../features/workspace'
import { LimitFaultDialog, ManualControlPanel, ManualHomingDialog } from '../features/manual'
import { PreviewPanel } from '../features/preview'
import { SettingsPanel } from '../features/settings'
import { useControllerConnection } from '../connection/client'
import { loadSystemInfo } from '../connection/system-info'
import { useTouchMode } from './useTouchMode'

const forceTouch = useTouchMode()
const { state, error, start, stop, chooseProgram, startDemo, stopDemo, startModel, startCycle, emergencyStop, resetEmergencyStop, setBlockDelete, setMachineControl, setSpindle, homeAll, handleLimit, finishManualHome, submittingHome, axisProfiles } = useControllerConnection()
const message = ref('')
const showMessage = ref(false)
const confirmReset = ref(false)
const resetPending = ref(false)
const canReset = computed(() => !state.value.limitFault && state.value.canEstop && state.value.estop === true)
watch(canReset, allowed => { if (!allowed) confirmReset.value = false }, { flush: 'sync' })
const sendingStart = ref(false)
const applicationVersion = __ARCNOS_VERSION__
const adminSudo = window.cncAdminSudo
const terminal = window.cncTerminal
const modelLibrary = window.cncModels
const ModelLibraryPanel = defineAsyncComponent(() => import('../features/models').then(module => module.ModelLibraryPanel))
const TerminalPanel = defineAsyncComponent(() => import('../features/terminal').then(module => module.TerminalPanel))
const terminalKey = 'betterlinuxcnc.terminal.enabled'
const terminalEnabled = ref(false)
try { terminalEnabled.value = localStorage.getItem(terminalKey) === 'true' } catch { /* Use the session default. */ }
terminal?.setEnabled(terminalEnabled.value)

function setTerminalEnabled(enabled: boolean) {
  terminal?.setEnabled(enabled)
  terminalEnabled.value = enabled
  try { localStorage.setItem(terminalKey, String(enabled)) } catch { /* Keep the current session preference. */ }
}

async function selectProgram() {
  try {
    await chooseProgram()
    showMessage.value = false
  } catch (problem) {
    showError(problem)
  }
}

async function launchCycle() {
  if (sendingStart.value) return
  sendingStart.value = true
  try {
    await startCycle()
  } catch (problem) {
    showError(problem)
  } finally {
    sendingStart.value = false
  }
}

function showError(problem: unknown) {
  const detail = problem instanceof Error ? problem.message : String(problem)
  message.value = detail.replace(/^(?:Error: )?Error invoking remote method '[^']+': (?:Error: )?/, '')
  showMessage.value = true
}

async function requestEmergencyStop(enabled: boolean) {
  if (enabled) {
    try { await emergencyStop() } catch (problem) { showError(problem) }
  } else if (canReset.value && !resetPending.value) {
    confirmReset.value = true
  }
}

async function confirmEmergencyStopReset() {
  if (!confirmReset.value || !canReset.value || resetPending.value) return
  confirmReset.value = false
  resetPending.value = true
  try { await resetEmergencyStop(true) }
  catch (problem) { showError(problem) }
  finally { resetPending.value = false }
}
</script>

<template>
  <WorkspacePage v-slot="{ activeSection }" :demo-active="state.orbitDemoActive" @stop-demo="stopDemo().catch(showError)" :terminal-enabled="terminalEnabled" :start-disabled="sendingStart || (!!state.programFile && !state.canStartCycle)"
    :can-estop="state.canEstop" :estop="state.estop" :reset-pending="resetPending" @start-cycle="launchCycle" @set-emergency-stop="requestEmergencyStop" @section-change="stop">
    <PreviewPanel v-if="activeSection === 'preview'" :file="state.programFile" />
    <ModelLibraryPanel v-else-if="activeSection === 'models'" :library="modelLibrary" :state="state" :start-model="startModel"
      :start-demo="startDemo" :home-all="homeAll" @cancel="stop" @estop="requestEmergencyStop(true)" />
    <ManualControlPanel v-else-if="activeSection === 'control'" :state="state" :error="error" :profiles="axisProfiles" :submitting-home="submittingHome"
      @home="homeAll" @start="start" @stop="stop" @power="setMachineControl('power', $event)" @spindle="setSpindle" @flood="setMachineControl('flood', $event)" @feed="setMachineControl('feed', $event)" />
    <SettingsPanel v-else-if="activeSection === 'settings'" v-model:force-touch="forceTouch" :version="applicationVersion"
      :block-delete="state.blockDelete" :can-set-block-delete="state.canSetBlockDelete" :set-block-delete="setBlockDelete"
      :load-info="loadSystemInfo" :admin-sudo="adminSudo" :terminal-enabled="terminalEnabled" @update:terminal-enabled="setTerminalEnabled" />
    <TerminalPanel v-else-if="activeSection === 'terminal' && terminalEnabled" :bridge="terminal" />
  </WorkspacePage>
  <LimitFaultDialog v-if="state.limitFault" :key="state.limitFault.id" :fault="state.limitFault"
    :jogging="state.jogging" :error="error || state.error" :can-estop="state.canEstop"
    @decide="handleLimit" @stop="stop" @estop="requestEmergencyStop(true)" />
  <ManualHomingDialog v-else-if="state.manualHomingAxes?.length" :state="state" :error="error" :submitting="submittingHome"
    @start="start" @stop="stop" @finish="finishManualHome" @estop="requestEmergencyStop(true)" />
  <!-- Drop the reset focus trap before a fast controller rejection can open its feedback. -->
  <Dialog v-if="confirmReset" v-model:open="confirmReset">
    <DialogContent class="sm:max-w-sm" :show-close-button="false"
      @close-auto-focus="event => { if (resetPending || showMessage) event.preventDefault() }">
      <DialogTitle>确认解除急停</DialogTitle>
      <DialogDescription>请确认机床无异常、急停原因已排除，人员已离开运动范围。</DialogDescription>
      <DialogFooter>
        <DialogClose as-child><Button type="button" variant="outline">取消</Button></DialogClose>
        <Button type="button" @click="confirmEmergencyStopReset">确认解除急停</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
  <Dialog v-if="!state.limitFault || state.limitFault.acknowledged" v-model:open="showMessage" :modal="false">
    <DialogContent :aria-describedby="undefined" class="sm:max-w-sm" @focus-outside.prevent>
      <DialogTitle>{{ message }}</DialogTitle>
      <Button v-if="state.connected && message === '请先选择加工程序'" @click="selectProgram">选择程序</Button>
      <DialogClose as-child><Button class="justify-self-end">确定</Button></DialogClose>
    </DialogContent>
  </Dialog>
</template>
