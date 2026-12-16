import { computed, onBeforeUnmount, provide, ref, watch } from 'vue'
import { useEventListener } from '@vueuse/core'
import { touchInput } from '@/components/ui/touch'

export function useTouchMode() {
  const key = 'betterlinuxcnc.touch.force'
  const forced = ref(false)
  try { forced.value = localStorage.getItem(key) === 'true' } catch { /* Session only. */ }
  watch(forced, value => {
    try { localStorage.setItem(key, String(value)) } catch { /* Session only. */ }
  })

  // Pointer events distinguish actual mouse movement from compatibility mouse events after a tap.
  const finger = ref(matchMedia('(pointer: coarse)').matches)
  useEventListener(window, ['pointerdown', 'pointermove'], (event: PointerEvent) => {
    if (event.pointerType === 'touch') finger.value = true
    if (event.pointerType === 'mouse' || event.pointerType === 'pen') finger.value = false
  }, { capture: true, passive: true })
  const active = computed(() => finger.value || forced.value)
  provide(touchInput, active)
  const root = document.documentElement
  watch(active, value => root.toggleAttribute('data-touch', value), { immediate: true, flush: 'sync' })
  onBeforeUnmount(() => root.removeAttribute('data-touch'))
  return forced
}
