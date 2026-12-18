<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { Play } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogTitle } from '@/components/ui/dialog'
import { orbitFixture, type ControlBridge, type ControlState, type ModelEntry } from '../../../bridge'

const props = defineProps<{
  entry: ModelEntry
  state: ControlState
  ready: boolean
  startModel: (name: string, revision: string, confirmed: true) => Promise<void>
  startDemo: ControlBridge['startDemo']
  homeAll: ControlBridge['homeAll']
}>()
const emit = defineEmits<{ estop: [] }>()
const confirm = ref(false)
const sending = ref(false)
const feedback = ref('')
const failed = ref(false)
const parked = ref<number[]>([])
const rotary = ref<number[]>([])
const units = ref(0)
const demo = computed(() => props.entry.orbit === true)
const fixture = computed(() => demo.value && props.state.orbitDemoFixture === true)
const home = computed(() => fixture.value && !props.state.orbitDemoReady)
const labels = {
  home: ['演示加工', '演示加工 · 确认回零', '确认使能并回零'],
  fixture: ['开始演示加工', '演示加工 · 确认展示路径', '确认并启动演示加工'],
  dry: ['空载演示', '现场确认 B/C 空载演示', '确认空载并启动演示'],
  program: ['加工', '确认加工', '确认并启动加工'],
}
const action = computed<keyof typeof labels>(() => home.value ? 'home' : fixture.value ? 'fixture' : demo.value ? 'dry' : 'program')
const reviewed = ref<typeof action.value>()
const blocked = computed(() => {
  const { state, entry } = props
  if (!demo.value && !entry.program) return entry.issue || '缺少加工程序'
  if (!state.connected || typeof state.estop !== 'boolean') return '机床未连接或状态已过期'
  if (state.limitFault) return '请先处理限位故障'
  if (state.estop) return '机床处于急停状态'
  if (state.orbitDemoActive) return fixture.value ? '演示加工中' : '空载演示中'
  if (state.jogging || state.manualHomingAxes?.length) return '请先完成点动或手动回零'
  if (state.blockDelete) return '已开启程序段跳过，请在设置中关闭后再操作'
  if (fixture.value && !entry.orbitProgram) return entry.issue || '请检查 Orbit 50 分度演示程序'
  if (fixture.value && !state.canEstop) return '急停控制不可用'
  if (home.value) return state.canHomeAll ? '' : state.homeReason || state.orbitDemoReason || '当前无法回零'
  if (fixture.value && !state.parkedBC) return '请检查 B/C 轴实际位置'
  if (demo.value) {
    if (!state.orbitDemoReady || !state.parkedXYZ || !state.linearUnits) return state.orbitDemoReason || '请先核对五轴回零和停放位置'
  } else if (!state.canLoadProgram) return '当前状态不允许加载程序'
  return ''
})
const allowed = computed(() => props.ready && !blocked.value && !sending.value)
const guidance = computed(() => {
  if (home.value) return [props.state.orbitDemoReason, '先确认使能并回零'].filter(Boolean).join(' · ')
  if (fixture.value) return '请现场核对假刀和展示路径'
  return demo.value ? '未启用假刀配置，仅支持 B/C 轴空载转位' : props.entry.program
})
function cancel() { confirm.value = false }
function stillValid() {
  return reviewed.value === action.value && allowed.value
    && (action.value !== 'fixture' || (rotary.value.length === 2 && rotary.value.every((v, i) => v === props.state.parkedBC?.[i])))
    && (!demo.value || home.value || (units.value === props.state.linearUnits && parked.value.length === 3
      && parked.value.every((value, i) => value === props.state.parkedXYZ?.[i])))
}
watch(() => props.state, () => {
  if (confirm.value && !stillValid()) cancel()
}, { flush: 'sync' })
watch(action, () => { feedback.value = ''; failed.value = false })
watch(() => props.ready, ready => { if (!ready) cancel() })
onMounted(() => {
  window.addEventListener('blur', cancel)
  document.addEventListener('visibilitychange', cancel)
})
onUnmounted(() => {
  window.removeEventListener('blur', cancel)
  document.removeEventListener('visibilitychange', cancel)
})

function review() {
  if (!allowed.value) return
  feedback.value = ''
  reviewed.value = action.value
  parked.value = [...(props.state.parkedXYZ ?? [])]
  rotary.value = [...(props.state.parkedBC ?? [])]
  units.value = props.state.linearUnits ?? 0
  confirm.value = true
}

async function submit() {
  if (!confirm.value || !stillValid()) return
  cancel()
  sending.value = true
  failed.value = false
  try {
    if (home.value) {
      await props.homeAll(true, props.entry.revision)
      return
    }
    if (demo.value) await props.startDemo(props.entry.revision, parked.value, true,
      fixture.value ? { id: orbitFixture, bc: [...rotary.value] } : undefined)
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
  <Button class="h-11 rounded-xl" :class="{ 'px-6': !demo }" :disabled="!allowed" @click="review">
    <Play />{{ labels[action][0] }}
  </Button>
  <Teleport defer to="#model-feedback">
    <p role="status" class="min-w-0 break-all text-right" :class="{ 'text-destructive': failed || state.error }">
      {{ sending ? '正在提交…' : failed ? feedback : state.error || blocked || feedback || guidance }}
    </p>
  </Teleport>
  <Dialog v-if="confirm" v-model:open="confirm">
    <DialogContent :show-close-button="false" class="max-h-[92svh] overflow-y-auto rounded-2xl">
      <DialogTitle>{{ labels[action][1] }}</DialogTitle>
      <DialogDescription class="break-all">
        {{ entry.name }}<template v-if="fixture"> / {{ entry.orbitProgram }}</template><template v-else-if="!demo"> / {{ entry.program }}</template>
      </DialogDescription>
      <template v-if="fixture">
        <p>请核实仅安装已确认的 3D 打印塑料假刀，无主轴电机、真刀、毛坯和夹具。人员已离开运动范围，总急停可用。</p>
        <template v-if="home">
          <p class="rounded-xl bg-muted p-3 font-semibold">使能 → Z 轴正向回零 → X、Y 轴同步负向回零</p>
          <p>确认回零全程无遮挡、无干涉。随后请按提示手动对准 B、C 轴零位。回零完成后须另行确认启动。</p>
        </template>
        <template v-else>
          <div class="rounded-xl bg-muted p-3 text-sm tabular-nums">
            <p>实际机床坐标（mm / °）</p>
            <span v-for="(value, i) in [...parked, ...rotary]" :key="i" class="mr-3 font-semibold">{{ 'XYZBC'[i] }} {{ value.toFixed(3) }}</span>
            <p class="mt-2 font-semibold">展示路径（mm）　X 180 → Y 125 → Z −15</p>
          </div>
          <p>现场确认五轴已回零，实际机床坐标 X、Y、Z、B、C 均为零。确认定位及 B 轴 0–70°、C 轴负向一整圈全程无干涉。结束后停在展示位。</p>
        </template>
      </template>
      <template v-else-if="demo">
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
        <Button v-if="fixture" class="h-11" variant="destructive" @click="cancel(); emit('estop')">急停</Button>
        <Button class="h-11" :disabled="!allowed" @click="submit">{{ labels[action][2] }}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
