<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArrowBigUp, ArrowDown, ArrowLeft, ArrowRight, ArrowUp, CornerDownLeft, Delete, KeyboardOff } from '@lucide/vue'

const props = defineProps<{ terminal?: boolean }>()
const emit = defineEmits<{ input: [key: string]; close: [] }>()
const shift = ref(false)
const control = ref(false)
const symbols = ref(false)
const rows = computed(() => {
  if (symbols.value) return ['1234567890', '!@#$%^&*()=', "[]{}<>|\\~`+", '?:;"\'/-_.']
  if (shift.value) return ['!@#$%^&*()', 'QWERTYUIOP?', 'ASDFGHJKL=+', 'ZXCVBNM<>']
  return ['1234567890', 'qwertyuiop/', 'asdfghjkl-_', 'zxcvbnm,.']
})

function press(key: string) {
  if (control.value && key === ' ') key = '\x00'
  if (control.value && /^[a-z]$/i.test(key)) key = String.fromCharCode(key.toUpperCase().charCodeAt(0) - 64)
  control.value = shift.value = false
  emit('input', key)
}
</script>

<template>
  <div class="screen-keys" role="group" aria-label="屏幕键盘" @pointerdown.prevent @mousedown.prevent>
    <div v-for="(row, index) in rows" :key="index" class="key-row">
      <button v-if="index === 3" type="button" class="modifier wide" :aria-pressed="shift" aria-label="切换大小写"
        @click="symbols = false; shift = !shift"><ArrowBigUp /></button>
      <button v-for="key in row" :key="key" type="button" @click="press(key)">{{ key }}</button>
      <button v-if="index === 0" type="button" class="modifier wide" aria-label="退格" @click="press('Backspace')"><Delete /></button>
      <button v-if="index === 3" type="button" class="modifier" aria-label="收起键盘" @click="emit('close')"><KeyboardOff /></button>
    </div>
    <div class="key-row">
      <button type="button" class="modifier" aria-label="切换符号" :aria-pressed="symbols"
        @click="symbols = !symbols; shift = control = false">{{ symbols ? 'ABC' : '#+=' }}</button>
      <template v-if="props.terminal">
        <button type="button" class="modifier" @click="press('Escape')">Esc</button>
        <button type="button" class="modifier" @click="press('Tab')">Tab</button>
        <button type="button" class="modifier" :aria-pressed="control" @click="control = !control">Ctrl</button>
      </template>
      <button type="button" class="space" @click="press(' ')">空格</button>
      <button type="button" class="modifier" aria-label="左移" @click="press('ArrowLeft')"><ArrowLeft /></button>
      <button v-if="terminal" type="button" class="modifier" aria-label="上移" @click="press('ArrowUp')"><ArrowUp /></button>
      <button v-if="terminal" type="button" class="modifier" aria-label="下移" @click="press('ArrowDown')"><ArrowDown /></button>
      <button type="button" class="modifier" aria-label="右移" @click="press('ArrowRight')"><ArrowRight /></button>
      <button v-if="terminal" type="button" class="accept wide" aria-label="回车" @click="press('Enter')"><CornerDownLeft /></button>
      <button v-else type="button" class="accept wide" @click="emit('close')">完成</button>
    </div>
  </div>
</template>

<style scoped>
.screen-keys {
  display: grid;
  gap: 6px;
  flex: none;
  user-select: none;
  touch-action: manipulation;
  padding: 10px;
  border-radius: 20px;
  background: #e2e4e9;
}
.key-row { display: flex; gap: 6px; }
button {
  flex: 1 1 0;
  min-width: 0;
  height: clamp(44px, 7.4svh, 54px);
  display: grid;
  place-items: center;
  border-radius: 10px;
  background: var(--card);
  box-shadow: 0 1px 1px #191e3129;
  font-size: 18px;
  font-weight: 500;
}
svg { width: 21px; height: 21px; }
.modifier { font-size: 15px; background: #caced7; }
.wide { flex-grow: 1.6; }
.space { flex-grow: 2.3; font-size: 15px; }
.accept, [aria-pressed=true] { color: var(--primary-foreground); background: var(--primary); }
button:active { color: white; background: var(--accent-foreground); box-shadow: none; }
button:focus-visible { outline: 2px solid var(--ring); }
</style>
