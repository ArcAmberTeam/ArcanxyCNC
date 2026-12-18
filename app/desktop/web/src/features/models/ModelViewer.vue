<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { Scan } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import type { ModelEntry, ModelLibraryBridge } from '../../../bridge'
import { ModelViewport } from './viewport'

const props = defineProps<{ entry: ModelEntry; file: string; library: ModelLibraryBridge }>()
const emit = defineEmits<{ ready: [value: boolean] }>()
const canvas = ref<HTMLCanvasElement>()
const error = ref('')
const loading = ref(true)
let view: ModelViewport | undefined

onMounted(() => {
  watch(() => props.file, async (file, _, cleanup) => {
    let cancelled = false
    cleanup(() => { cancelled = true; view?.dispose(); view = undefined })
    emit('ready', false)
    loading.value = true
    error.value = ''
    try {
      const bytes = await props.library.read(props.entry.name, props.entry.revision, file)
      if (cancelled) return
      view = new ModelViewport(canvas.value!, true)
      await view.load(file, bytes)
      if (!cancelled) emit('ready', true)
    } catch (problem) {
      if (!cancelled) error.value = problem instanceof Error ? problem.message : '无法预览此文件'
    } finally {
      if (!cancelled) loading.value = false
    }
  }, { immediate: true })
})
</script>

<template>
  <div class="relative min-h-0 flex-1 overflow-hidden rounded-2xl bg-[#e7e7e8]">
    <canvas ref="canvas" :aria-label="file + ' 三维预览'" :aria-busy="loading"
      class="absolute inset-0 size-full touch-none cursor-grab active:cursor-grabbing"
      :class="{ invisible: error || loading }" />
    <p v-if="error || loading" role="status" class="absolute inset-0 grid place-items-center break-all p-6 text-sm text-muted-foreground">
      {{ error || '正在载入模型…' }}
    </p>
    <Button v-else class="absolute right-3 bottom-3 size-11 rounded-full bg-white" variant="ghost" aria-label="重置视角"
      title="重置视角" @click="view?.reset()"><Scan class="size-5" /></Button>
  </div>
</template>
