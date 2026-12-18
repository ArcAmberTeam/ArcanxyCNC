<script setup lang="ts">
import { nextTick, onMounted, ref, shallowRef } from 'vue'
import { ChevronLeft, RefreshCw } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import type { ControlBridge, ControlState, ModelEntry, ModelLibraryBridge } from '../../../bridge'
import ModelThumbnail from './ModelThumbnail.vue'
import ModelViewer from './ModelViewer.vue'
import ModelAction from './ModelAction.vue'

const props = defineProps<{
  library?: ModelLibraryBridge
  state: ControlState
  startModel: (name: string, revision: string, confirmed: true) => Promise<void>
  startDemo: ControlBridge['startDemo']
  homeAll: ControlBridge['homeAll']
}>()
const emit = defineEmits<{ cancel: []; estop: [] }>()
const entries = shallowRef<ModelEntry[]>([])
const selected = shallowRef<ModelEntry>()
const directory = ref('')
const file = ref('')
const loading = ref(false)
const ready = ref(false)
const error = ref('')
const back = ref<HTMLButtonElement>()
let previous: HTMLElement | undefined
let queue = Promise.resolve()

function schedule(task: () => Promise<void>) {
  queue = queue.then(task, task)
}
function stamp(time: number) {
  const date = new Date(time)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

async function refresh() {
  if (!props.library || loading.value) return
  error.value = ''
  loading.value = true
  try {
    const catalog = await props.library.list()
    entries.value = catalog.entries
    directory.value = catalog.directory
  } catch {
    error.value = '无法读取 3dlist，请检查目录及读取权限后刷新'
    entries.value = []
  } finally { loading.value = false }
}

function select(entry: ModelEntry, event: MouseEvent) {
  previous = event.currentTarget as HTMLElement
  file.value = entry.models[0]
  ready.value = false
  selected.value = entry
  nextTick(() => back.value?.focus())
}

function close() {
  emit('cancel')
  selected.value = undefined
  nextTick(() => previous?.focus({ preventScroll: true }))
}
onMounted(refresh)
</script>

<template>
  <section class="library">
    <div v-show="!selected" class="flex min-h-0 flex-1 flex-col">
      <header class="flex h-12 shrink-0 items-center gap-4">
        <h1 class="text-lg font-semibold">模型</h1>
        <span class="ml-auto truncate text-xs text-muted-foreground" :title="directory">{{ directory }}</span>
        <Button variant="ghost" class="size-11 rounded-full" aria-label="刷新模型列表" :disabled="loading || !library" @click="refresh">
          <RefreshCw :class="{ 'animate-spin': loading }" />
        </Button>
      </header>
      <p v-if="!library || loading || error || !entries.length" class="m-auto text-center text-sm text-muted-foreground" role="status">
        {{ !library ? '请在桌面端打开本地模型库' : loading ? '正在读取模型…' : error || '在 3dlist 中按模型名称新建文件夹，放入三维文件和加工程序后刷新。' }}
      </p>
      <div v-else class="gallery">
        <button v-for="entry in entries" :key="entry.name + entry.revision" type="button"
          class="min-w-0 self-start rounded-xl text-left focus-visible:outline-2 focus-visible:outline-primary"
          :aria-label="entry.name" :title="entry.name" @click="select(entry, $event)">
          <ModelThumbnail :entry="entry" :library="library" :schedule="schedule" />
          <strong class="mt-2 block truncate px-1 text-[16px] font-semibold">{{ entry.name }}</strong>
          <time class="mt-2 block px-1 text-[13px] text-muted-foreground tabular-nums">{{ stamp(entry.modified) }}</time>
        </button>
      </div>
    </div>
    <template v-if="selected && library">
      <header class="flex items-center gap-3 pb-3">
        <button ref="back" class="grid size-11 shrink-0 place-items-center rounded-full hover:bg-muted" aria-label="返回模型列表" @click="close">
          <ChevronLeft />
        </button>
        <h1 class="min-w-0 flex-1 truncate text-lg font-semibold" :title="selected.name">{{ selected.name }}</h1>
        <select v-if="selected.models.length > 1" v-model="file" aria-label="预览文件" class="h-11 max-w-[32%] truncate rounded-xl bg-muted px-3 text-sm"
          @change="emit('cancel')">
          <option v-for="model in selected.models" :key="model" :value="model">{{ model }}</option>
        </select>
        <ModelAction :entry="selected" :state="state" :ready="ready" :start-model="startModel"
          :start-demo="startDemo" :home-all="homeAll" @estop="emit('estop')" />
      </header>
      <ModelViewer :entry="selected" :file="file" :library="library" @ready="ready = $event" />
      <div id="model-feedback" class="flex min-h-10 items-center justify-between gap-3 pt-2 text-sm text-muted-foreground">
        <span class="max-w-[40%] truncate" :title="file">{{ file }}</span>
      </div>
    </template>
  </section>
</template>

<style scoped>
.library {
  display: flex;
  flex-direction: column;
  height: calc(100svh - 14px);
  margin: 7px 7px 7px 0;
  padding: 10px 18px;
  background: var(--card);
  border-radius: 22px;
}
.gallery {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 24px 20px;
  padding: 5px 3px 18px;
  overflow-y: auto;
}
.gallery button:hover strong { color: var(--primary); }
@media (max-width: 890px) {
  .gallery { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (min-width: 1600px) {
  .gallery { grid-template-columns: repeat(auto-fill, minmax(370px, 1fr)); }
}
</style>
