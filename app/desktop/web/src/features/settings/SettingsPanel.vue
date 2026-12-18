<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { Cpu, Monitor, MemoryStick, Terminal } from '@lucide/vue'
import { Switch } from '@/components/ui/switch'
import { Card } from '@/components/ui/card'
import type { AdminSudoBridge, SystemInfo } from '../../../bridge'
import AdminSudoSettings from './AdminSudoSettings.vue'

const props = defineProps<{
  version: string
  loadInfo: () => Promise<SystemInfo>
  adminSudo?: AdminSudoBridge
  terminalEnabled: boolean
  blockDelete: boolean | null
  canSetBlockDelete: boolean
  setBlockDelete: (enabled: boolean) => Promise<void>
}>()
const emit = defineEmits<{ 'update:terminalEnabled': [enabled: boolean] }>()
const forceTouch = defineModel<boolean>('forceTouch', { required: true })
const changing = ref(false)
const settingError = ref('')
const settingStatus = computed(() => {
  if (changing.value) return '等待机床确认…'
  if (typeof props.blockDelete !== 'boolean') return '状态未知'
  return props.blockDelete ? '已开启' : '已关闭'
})

async function changeBlockDelete(enabled: boolean) {
  if (changing.value || !props.canSetBlockDelete || props.blockDelete !== !enabled) return
  changing.value = true
  settingError.value = ''
  try {
    await props.setBlockDelete(enabled)
  } catch (problem) {
    const detail = problem instanceof Error ? problem.message : String(problem)
    settingError.value = detail.replace(/^(?:Error: )?Error invoking remote method '[^']+': (?:Error: )?/, '')
  } finally { changing.value = false }
}

const snapshot = ref<SystemInfo | null>(null)
const loading = ref(false)
let active = false
let timer: ReturnType<typeof setTimeout> | undefined
const gib = (bytes: number) => `${(bytes / 1024 ** 3).toFixed(1)} GiB`
const rows = computed(() => {
  const info = snapshot.value
  return [
    { label: 'CPU', icon: Cpu, value: info?.cpu?.model || '-' },
    { label: 'GPU', icon: Monitor, value: info?.gpus?.map(gpu => gpu.model).join(' / ') || '-' },
    { label: '内存', icon: MemoryStick, value: info?.memory ? gib(info.memory.totalBytes) : '-' },
    { label: 'Linux 内核', icon: Terminal, value: info?.kernel || '-' },
  ]
})

async function refresh() {
  if (loading.value) return
  if (timer) clearTimeout(timer)
  loading.value = true
  try {
    const result = await props.loadInfo()
    if (active) snapshot.value = result
  } catch {
    if (active) snapshot.value = null
  } finally {
    if (active) {
      loading.value = false
      timer = setTimeout(() => {
        if (document.visibilityState === 'visible') void refresh()
      }, 10000)
    }
  }
}
function visible() { if (document.visibilityState === 'visible') void refresh() }
onMounted(() => { active = true; void refresh(); document.addEventListener('visibilitychange', visible) })
onUnmounted(() => { active = false; if (timer) clearTimeout(timer); document.removeEventListener('visibilitychange', visible) })
</script>

<template>
  <section aria-label="系统设置" class="flex min-h-svh flex-col items-center px-6 pb-8 pt-[12svh]">
    <h1 class="select-none text-[clamp(3rem,14vw,12rem)] font-semibold leading-none tracking-[-0.06em] text-black">ArcnOS</h1>
    <p class="mt-4 text-lg tabular-nums tracking-wide text-black" aria-label="系统版本">{{ version }}</p>
    <div class="mt-10 w-full max-w-5xl">
      <Card as="section" aria-label="加工设置">
        <div class="flex items-center justify-between gap-4 py-1">
          <div>
            <h2 class="font-medium">程序段跳过 <span class="ml-2 text-sm font-normal text-muted-foreground">Block Delete</span></h2>
            <p id="block-delete-hint" class="mt-1 text-sm text-muted-foreground">
              开启后会跳过以 / 开头的程序行，并禁止自动加工和 Orbit 50 演示。关闭后这些行会参与执行。
            </p>
            <p v-if="settingError" role="alert" class="mt-1 text-sm text-destructive">{{ settingError }}</p>
            <p v-else-if="!canSetBlockDelete && !changing" class="mt-1 text-sm text-muted-foreground">
              {{ typeof blockDelete === 'boolean' ? '请在机床空闲且无待处理任务时更改' : '等待机床反馈' }}
            </p>
          </div>
          <div class="flex shrink-0 items-center gap-3">
            <span role="status" class="text-sm text-muted-foreground">{{ settingStatus }}</span>
            <Switch aria-label="程序段跳过" aria-describedby="block-delete-hint" :model-value="blockDelete === true"
              :disabled="!canSetBlockDelete || changing || typeof blockDelete !== 'boolean'" @update:model-value="changeBlockDelete" />
          </div>
        </div>
      </Card>
      <Card as="article" aria-label="系统信息" class="mt-6" :aria-busy="loading">
        <dl class="divide-y divide-border/60">
          <div v-for="row in rows" :key="row.label" role="group" :aria-label="row.label" class="flex items-center justify-between gap-6 py-4">
            <dt class="flex shrink-0 items-center gap-3 text-sm text-muted-foreground">
              <component :is="row.icon" class="size-4" aria-hidden="true" />
              {{ row.label }}
            </dt>
            <dd class="min-w-0 break-words text-right text-base font-medium text-card-foreground">{{ row.value }}</dd>
          </div>
        </dl>
      </Card>
      <Card as="section" aria-label="输入设备" class="mt-6">
        <div class="flex items-center justify-between gap-4 py-1">
          <div>
            <h2 class="font-medium">触屏模式</h2>
            <p id="touch-hint" class="mt-1 text-sm text-muted-foreground">默认自动识别触摸。若触屏被识别为鼠标，开启后始终隐藏指针并启用屏幕键盘。</p>
          </div>
          <Switch v-model="forceTouch" aria-label="触屏模式" aria-describedby="touch-hint" />
        </div>
      </Card>
      <section aria-label="开发者选项" class="mt-6">
        <h2 class="mb-2 px-2 text-base font-semibold">开发者选项</h2>
        <Card>
          <AdminSudoSettings :bridge="adminSudo" />
          <div class="flex items-center justify-between gap-4 py-2">
            <span>启用终端</span>
            <Switch aria-label="启用终端" :model-value="terminalEnabled" @update:model-value="emit('update:terminalEnabled', $event)" />
          </div>
        </Card>
      </section>
    </div>
  </section>
</template>
