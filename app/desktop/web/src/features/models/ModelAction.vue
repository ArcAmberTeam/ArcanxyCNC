<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { Play } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogTitle } from '@/components/ui/dialog'
import type { ControlState, ModelEntry } from '../../../bridge'

const props = defineProps<{
  entry: ModelEntry
  state: ControlState
  ready: boolean
  startModel: (name: string, revision: string, confirmed: true) => Promise<void>
  startDemo: (revision: string, xyz: readonly number[], confirmed: true) => Promise<void>
}>()
const confirm = ref(false)
const sending = ref(false)
const feedback = ref('')
const failed = ref(false)
const parked = ref<number[]>([])
const units = ref(0)
const demo = computed(() => props.entry.orbit === true)
const blocked = computed(() => {
  const { state, entry } = props
  if (!demo.value && !entry.program) return entry.issue || '缺少加工程序'
  if (!state.connected || state.estop === null) return '机床未连接或状态已过期'
  if (state.limitFault) return '请先处理限位故障'
  if (state.estop) return '机床处于急停状态'
  if (state.orbitDemoActive) return '空载演示中'
  if (state.jogging || state.manualHomingAxes?.length) return '请先完成点动或手动回零'
  if (demo.value) {
    if (!state.orbitDemoReady || !state.parkedXYZ || !state.linearUnits) return state.orbitDemoReason || '请先核对五轴回零和停放位置'
  } else if (!state.canLoadProgram) return '当前状态不允许加载程序'
  return ''
})
const allowed = computed(() => props.ready && !blocked.value && !sending.value)
function cancel() { confirm.value = false }
function samePosition() {
  return !demo.value || (units.value === props.state.linearUnits && parked.value.length === 3
    && parked.value.every((value, i) => value === props.state.parkedXYZ?.[i]))
}
watch(() => props.state, () => {
  if (confirm.value && (!allowed.value || !samePosition())) cancel()
})
watch(() => props.ready, ready => { if (!ready) cancel() })
onMounted(() => window.addEventListener('blur', cancel))
onUnmounted(() => window.removeEventListener('blur', cancel))

function review() {
  if (!allowed.value) return
  feedback.value = ''
  parked.value = [...(props.state.parkedXYZ ?? [])]
  units.value = props.state.linearUnits ?? 0
  confirm.value = true
}

async function submit() {
  if (!confirm.value || !allowed.value || !samePosition()) return
  cancel()
  sending.value = true
  failed.value = false
  try {
    if (demo.value) await props.startDemo(props.entry.revision, parked.value, true)
    else await props.startModel(props.entry.name, props.entry.revision, true)
    feedback.value = demo.value ? '演示请求已受理' : '加工请求已受理'
  } catch (problem) {
    failed.value = true
    const detail = problem instanceof Error ? problem.message : String(problem)
    feedback.value = detail.replace(/^(?:Error: )?Error invoking remote method '[^']+': (?:Error: )?/, '')
  } finally { sending.value = false }
}
</script>

<template>
  <Button v-if="demo" class="h-11 rounded-xl" :disabled="!allowed" @click="review">
    <Play />空载演示
  </Button>
  <Button v-else class="h-11 rounded-xl px-6" :disabled="!allowed" @click="review">
    <Play />加工
  </Button>
  <Teleport defer to="#model-feedback">
    <p role="status" class="min-w-0 break-all text-right" :class="{ 'text-destructive': failed || state.error }">
      {{ sending ? '正在提交…' : failed ? feedback : state.error || blocked || feedback || (demo ? '仅 B/C 轴空载转位' : entry.program) }}
    </p>
  </Teleport>
  <Dialog v-if="confirm" v-model:open="confirm">
    <DialogContent :show-close-button="false" class="max-h-[92svh] overflow-y-auto rounded-2xl">
      <DialogTitle>{{ demo ? '现场确认 B/C 空载演示' : '确认加工' }}</DialogTitle>
      <DialogDescription class="break-all">
        {{ entry.name }}<template v-if="!demo"> / {{ entry.program }}</template>
      </DialogDescription>
      <template v-if="demo">
        <p class="rounded-xl bg-white p-3 text-sm tabular-nums">
          实际机床坐标（mm）<br>
          <span v-for="(value, i) in parked" :key="i" class="mr-4 font-semibold">{{ 'XYZ'[i] }} {{ (value / units).toFixed(3) }}</span>
        </p>
        <p>请现场核对 XYZ 已停在指定安全位，五轴已回零，B、C 均在 0°。确认空台、无刀具刀柄和毛坯，主轴动力已隔离。</p>
        <p>确认 B 轴 0–70°、C 轴整圈转动范围内无人、无遮挡。仅转动 B/C 轴，不上电、不回零。</p>
      </template>
      <p v-else>将加载上方程序，按当前方案启动加工，可能自动上电并回零。请核对程序、刀具、装夹和工件零点，确认回零及加工范围内无人、无遮挡。</p>
      <DialogFooter>
        <DialogClose as-child><Button variant="outline" class="h-11">取消</Button></DialogClose>
        <Button class="h-11" :disabled="!allowed" @click="submit">{{ demo ? '确认空载并启动演示' : '确认并启动加工' }}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
