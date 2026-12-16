<script setup lang="ts">
import { inject, ref } from 'vue'
import { Delete, X } from '@lucide/vue'
import { touchInput } from '@/components/ui/touch'

defineOptions({ inheritAttrs: false })
const emit = defineEmits<{ input: [event: Event] }>()
const touch = inject(touchInput)
const input = ref<HTMLInputElement>()
const open = ref(false)
const draft = ref('')
const replace = ref(false)
const above = ref(false)
let original = ''

function edit() {
  const target = input.value
  if (!touch?.value || !target || target.readOnly || target.matches(':disabled')) return
  const rect = target.getBoundingClientRect()
  above.value = rect.right > window.innerWidth - 330 && rect.top + rect.height / 2 > window.innerHeight / 2
  original = draft.value = target.value
  replace.value = true
  open.value = true
}

function press(key: string) {
  const value = draft.value
  if (key === '退格') draft.value = value.slice(0, -1)
  else if (key === '清空') draft.value = ''
  else if (key === '±') draft.value = value.startsWith('-') ? value.slice(1) : '-' + value
  else {
    const prefix = replace.value ? '' : value
    if (key === '.' && prefix.includes('.')) return
    draft.value = key === '.' && (prefix === '-' || !prefix) ? prefix + '0.' : prefix + key
  }
  replace.value = false
}

function accept() {
  const target = input.value
  if (!target || target !== document.activeElement || target.matches(':disabled') || target.readOnly) return
  open.value = false
  if (target.value !== original || draft.value === original) return
  // Preserve the native numeric input, validation and the form's explicit save action.
  const value = draft.value.replace(/\.$/, '')
  target.value = value
  if (value && !target.value) {
    target.value = original
    return
  }
  target.dispatchEvent(new Event('input', { bubbles: true }))
}
</script>

<template>
  <input ref="input" type="number" inputmode="none" v-bind="$attrs" @click="edit" @input="emit('input', $event)"
    @keydown="open = false" @blur="open = false" />
  <Teleport to="body">
    <div v-if="open" class="number-pad" :class="{ above }" role="group" aria-label="数字键盘"
      @pointerdown.prevent @mousedown.prevent>
      <output class="value" :class="{ replace }" aria-label="待输入数值">{{ draft || '—' }}</output>
      <button type="button" aria-label="取消输入" @click="open = false"><X /></button>
      <button v-for="key in ['7','8','9','退格','4','5','6','清空','1','2','3','±','0','.']"
        :key="key" type="button" :aria-label="key" :class="{ modifier: key.length > 1 }"
        :disabled="(key === '±' && !!input?.min && Number(input.min) >= 0) || (key === '.' && input?.step === '1')" @click="press(key)">
        <Delete v-if="key === '退格'" /><template v-else>{{ key }}</template>
      </button>
      <button type="button" class="accept" :disabled="draft === '-' || !Number.isFinite(Number(draft))" @click="accept">完成</button>
    </div>
  </Teleport>
</template>

<style scoped>
.number-pad {
  position: fixed;
  z-index: 40;
  bottom: 12px;
  right: 18px;
  width: 306px;
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  grid-auto-rows: 46px;
  gap: 6px;
  padding: 10px;
  border-radius: 20px;
  background: #e2e4e9;
  box-shadow: 0 8px 32px #191e3129;
  user-select: none;
  touch-action: manipulation;
}
.above { top: 12px; bottom: auto; }
.value { grid-column: span 3; overflow: auto hidden; align-self: center; text-align: right; padding-inline: 10px; font-size: 22px; font-variant-numeric: tabular-nums; }
.replace { color: var(--primary); }
button { display: grid; place-items: center; border-radius: 10px; background: var(--card); box-shadow: 0 1px 1px #191e3129; font-size: 19px; }
svg { width: 21px; }
.modifier { font-size: 15px; background: #caced7; }
.accept { grid-column: span 2; font-size: 16px; color: white; background: var(--primary); }
button:active { background: var(--accent); color: var(--accent-foreground); }
button:disabled { opacity: 0.4; }
</style>
