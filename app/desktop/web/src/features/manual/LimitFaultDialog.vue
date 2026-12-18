<script setup lang="ts">
import { computed, ref } from 'vue'
import { TriangleAlert } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog'
import type { LimitDecision, LimitFault } from '../../../bridge'
import JogButton from './JogButton.vue'

const props = defineProps<{ fault: LimitFault; jogging: boolean; canEstop: boolean; error: string }>()
const emit = defineEmits<{ decide: [id: string, decision: LimitDecision]; stop: []; estop: [] }>()
const armed = ref(false)
const labels = computed(() => [...new Set(props.fault.contacts.map(pin => pin.slice(0, -1)))].join('、'))
function decide(decision: LimitDecision) {
  emit('decide', props.fault.id, decision)
}
</script>

<template>
  <div v-if="fault.acknowledged" role="status"
    class="pointer-events-none fixed bottom-3 left-1/2 z-50 -translate-x-1/2 rounded-lg bg-destructive px-4 py-2 font-semibold text-white shadow">
    {{ fault.contacts.join('、') }} 限位仍触发 · 运动已锁定
  </div>
  <Dialog v-else :open="true">
    <DialogContent :show-close-button="false" class="max-h-[94svh] gap-4 overflow-y-auto rounded-2xl sm:max-w-md"
      @escape-key-down.prevent="emit('stop')" @interact-outside.prevent="emit('stop')" @open-auto-focus.prevent>
      <div class="flex items-center justify-between">
        <DialogTitle class="flex items-center gap-2 text-2xl"><TriangleAlert class="size-7 text-destructive" />故障</DialogTitle>
        <Button type="button" variant="destructive" class="h-11 px-5" :disabled="!canEstop" @click="emit('estop')">急停</Button>
      </div>
      <DialogDescription class="text-lg font-medium text-foreground">请检查 {{ labels }} 轴是否触碰限位</DialogDescription>
      <div role="alert" class="flex items-center gap-2 rounded-lg bg-muted p-3">
        <span v-for="pin in fault.contacts" :key="pin" class="font-mono text-xl font-bold">{{ pin }}</span>
        <span class="ml-auto text-sm">{{ fault.active ? '限位仍触发' : '限位已松开' }}</span>
      </div>
      <template v-if="fault.context === 'program'">
        <p class="text-sm">{{ fault.canResume ? '原程序仍暂停，位置未变化。请确认现场安全后再继续。' :
          '无法确认原任务和位置安全。请中止加工，排除故障后重新回零。' }}</p>
        <Button type="button" class="h-12" :disabled="!fault.canResume" @click="decide('resume')">确认并继续加工</Button>
        <Button type="button" class="h-12" variant="destructive" @click="decide('abort')">中止</Button>
      </template>
      <template v-else-if="fault.plan && (fault.canRetreat || fault.recovering)">
        <p>{{ fault.plan.axis }}{{ fault.plan.direction > 0 ? '+' : '−' }} 方向退让，最多 {{ fault.plan.distance }} mm，
          速度 {{ fault.plan.speed }} mm/s。按住才动，松手停止。</p>
        <JogButton v-if="armed || fault.recovering" :disabled="!fault.canRetreat" :cancel="!jogging" label="按住退让"
          class="h-16 bg-primary text-lg text-primary-foreground data-[held=true]:bg-destructive"
          @start="decide('retreat')" @stop="emit('stop')">按住退让</JogButton>
        <Button v-else class="h-12" @click="armed = true">确认</Button>
        <Button variant="outline" class="h-12" :disabled="jogging" @click="decide('acknowledge')">取消退让</Button>
      </template>
      <template v-else>
        <p class="text-sm">不满足安全退让条件，请保持停机并现场检查。确认只关闭提示，不会启动电机。</p>
        <Button class="h-12" :disabled="jogging" @click="decide('acknowledge')">确认</Button>
      </template>
      <p v-if="error" role="alert" class="text-sm text-destructive">{{ error }}</p>
    </DialogContent>
  </Dialog>
</template>
