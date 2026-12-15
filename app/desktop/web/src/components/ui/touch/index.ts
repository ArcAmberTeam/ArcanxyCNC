import type { InjectionKey, Ref } from 'vue'

export const touchInput: InjectionKey<Readonly<Ref<boolean>>> = Symbol('touchInput')
export { default as ScreenKeyboard } from './ScreenKeyboard.vue'
