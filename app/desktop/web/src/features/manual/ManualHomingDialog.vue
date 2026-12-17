<script setup lang="ts">
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog'
import type { ControlState, JogAxis, JogDirection, JogRequest } from '../../../bridge'
import JogButton from './JogButton.vue'

const props = defineProps<{ state: ControlState; error: string; submitting: boolean }>()
const emit = defineEmits<{
  start: [request: JogRequest]
  stop: []
  finish: [decision: 'confirm' | 'cancel']
  estop: []
}>()
function feed(axis: JogAxis) {
  const config = props.state.axes[axis]
  return config?.unit === 'deg' && Number.isFinite(config.maxFeed) ? Math.min(30, config.maxFeed) : 0
}
function start(axis: JogAxis, direction: JogDirection) {
  if (!props.submitting && props.state.canJog && props.state.jogMode === 'joint' && feed(axis) > 0) {
    emit('start', { axis, direction, feedRate: feed(axis) })
  }
}
</script>

<template>
  <Dialog :open="true">
    <DialogContent :show-close-button="false" class="max-h-[94svh] overflow-y-auto rounded-2xl sm:max-w-md"
      @escape-key-down.prevent="emit('stop')" @interact-outside.prevent="emit('stop')">
      <DialogTitle>手动回零轴</DialogTitle>
      <DialogDescription>
        XYZ 已回零。长按 − 或 + 调整旋转轴，松开即停。对准机械零位并停稳后，确认将当前位置设为 0°。
      </DialogDescription>
      <div v-for="axis in state.manualHomingAxes" :key="axis" role="group" :aria-label="axis + ' 轴手动回零'"
        class="grid grid-cols-[1fr_5rem_1fr] items-center gap-3 rounded-xl bg-muted p-3 text-center">
        <JogButton :label="axis + ' 轴负向微调'" :disabled="submitting || !state.canJog || state.jogMode !== 'joint' || feed(axis) <= 0"
          :cancel="!state.jogging" class="h-16 rounded-xl border bg-background text-3xl data-[held=true]:bg-primary data-[held=true]:text-primary-foreground"
          @start="start(axis, -1)" @stop="emit('stop')">−</JogButton>
        <strong class="text-2xl">{{ axis }}</strong>
        <JogButton :label="axis + ' 轴正向微调'" :disabled="submitting || !state.canJog || state.jogMode !== 'joint' || feed(axis) <= 0"
          :cancel="!state.jogging" class="h-16 rounded-xl border bg-background text-3xl data-[held=true]:bg-primary data-[held=true]:text-primary-foreground"
          @start="start(axis, 1)" @stop="emit('stop')">+</JogButton>
      </div>
      <p v-if="error || state.error" role="alert" class="text-sm text-destructive">{{ error || state.error }}</p>
      <div class="flex items-center gap-3">
        <Button type="button" variant="destructive" class="mr-auto h-12 px-6" :disabled="!state.canEstop" @click="emit('estop')">急停</Button>
        <Button type="button" variant="outline" class="h-12" :disabled="submitting || state.jogging || !state.canCancelManualHome" @click="emit('finish', 'cancel')">取消</Button>
        <Button type="button" class="h-12 px-7" :disabled="submitting || state.jogging || !state.canConfirmManualHome" @click="emit('finish', 'confirm')">确认</Button>
      </div>
    </DialogContent>
  </Dialog>
</template>
