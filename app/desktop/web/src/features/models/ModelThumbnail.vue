<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { Box } from '@lucide/vue'
import type { ModelEntry, ModelLibraryBridge } from '../../../bridge'
import { ModelViewport } from './viewport'

const props = defineProps<{ entry: ModelEntry; library: ModelLibraryBridge; schedule: (task: () => Promise<void>) => void }>()
const canvas = ref<HTMLCanvasElement>()
const unavailable = ref(false)
let observer: IntersectionObserver
let stopped = false

async function thumbnail() {
  if (stopped || !canvas.value) return
  const target = canvas.value
  const { entry, library } = props
  const read = (file: string) => library.read(entry.name, entry.revision, file)
  if (entry.cover) {
    try {
      const image = await createImageBitmap(new Blob([await read(entry.cover)]))
      target.width = 640
      target.height = 480
      const scale = Math.max(640 / image.width, 480 / image.height)
      const w = image.width * scale, h = image.height * scale
      target.getContext('2d')!.drawImage(image, (640 - w) / 2, (480 - h) / 2, w, h)
      image.close()
      return
    } catch { /* Fall back to a view of the part. */ }
  }
  for (const file of entry.models) {
    let view: ModelViewport | undefined
    try {
      if (stopped) return
      const data = await read(file)
      if (stopped) return
      view = new ModelViewport(target, false)
      await view.load(file, data)
      return
    } catch { /* Try the next available representation. */ }
    finally { view?.dispose() }
  }
  unavailable.value = true
}

onMounted(() => {
  observer = new IntersectionObserver(records => {
    if (records.some(item => item.isIntersecting)) {
      observer.disconnect()
      props.schedule(thumbnail)
    }
  })
  observer.observe(canvas.value!)
})
onBeforeUnmount(() => { stopped = true; observer.disconnect() })
</script>

<template>
  <span class="relative block aspect-[4/3] overflow-hidden rounded-xl bg-[#e7e7e8]">
    <canvas ref="canvas" aria-hidden="true" class="absolute inset-0 size-full" />
    <Box v-if="unavailable" class="absolute inset-0 m-auto size-12 text-muted-foreground" aria-label="缩略图不可用" />
  </span>
</template>
