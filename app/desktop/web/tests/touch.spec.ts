import { expect, test } from '@playwright/test'

test.use({ hasTouch: true })

test('touch typing stays inside the password dialog and never submits it', async ({ page }) => {
  await page.addInitScript(() => {
    window.cncAdminSudo = {
      maintenanceStatus: async () => false, status: async () => false, needsSetup: async () => false,
      setMaintenanceEnabled: async () => { throw new Error('Unexpected submit') },
      enroll: async () => false, setEnabled: async () => false,
    }
  })
  await page.goto('/')
  await page.getByRole('button', { name: '设置', exact: true }).tap()
  await page.getByRole('switch', { name: 'cnc-maint 运维账户' }).tap()
  const dialog = page.getByRole('dialog')
  const first = dialog.getByLabel('设置运维密码')
  const second = dialog.getByLabel('确认新密码')
  const keyboard = dialog.getByRole('group', { name: '屏幕键盘' })
  const key = (name: string) => keyboard.getByRole('button', { name, exact: true })
  await first.tap()
  await expect(keyboard).toBeInViewport({ ratio: 1 })
  await expect.poll(async () => (await key('a').boundingBox())!.width).toBeGreaterThanOrEqual(44)
  await expect.poll(async () => (await key('a').boundingBox())!.height).toBeGreaterThanOrEqual(44)
  await expect(first).toHaveAttribute('type', 'password')
  await page.screenshot({ path: test.info().outputPath('dialog-keyboard.png') })
  for (const name of ['切换大小写', 'A', '1', '切换符号', '@', '退格', '#']) await key(name).tap()
  await expect(first).toBeFocused()
  await expect(first).toHaveValue('A1#')
  await second.tap()
  await key('2').tap()
  await expect(second).toHaveValue('2')
  await key('完成').tap()
  await expect(keyboard).toHaveCount(0)
  await expect(dialog).toBeVisible()
  await expect(dialog.getByRole('alert')).toHaveCount(0)
})

test('terminal keyboard resizes the screen, supports shell keys and closes with the session', async ({ page }) => {
  const input: string[] = []
  await page.exposeFunction('recordKey', (key: string) => input.push(key))
  await page.addInitScript(() => {
    localStorage.setItem('betterlinuxcnc.terminal.enabled', 'true')
    const record = (window as unknown as { recordKey(key: string): void }).recordKey
    window.cncTerminal = {
      setEnabled() {}, async open() {}, close() {}, consumed() {}, resize() {},
      input: (_, text) => record(text), onEvent: () => () => {},
    }
  })
  await page.goto('/')
  await page.getByRole('button', { name: '终端', exact: true }).tap()
  const terminal = page.getByRole('region', { name: '系统终端' })
  const keyboard = page.getByRole('group', { name: '屏幕键盘' })
  await expect(terminal.locator('textarea')).toBeFocused()
  const initial = (await terminal.boundingBox())!
  await terminal.tap()
  await expect(keyboard).toBeInViewport({ ratio: 1 })
  const resized = (await terminal.boundingBox())!
  expect(resized.height).toBeLessThan(initial.height)
  expect(resized.y + resized.height).toBeLessThanOrEqual((await keyboard.boundingBox())!.y)
  await page.screenshot({ path: test.info().outputPath('terminal-keyboard.png') })
  for (const name of ['l', 's', '空格', '/', 'Tab', '上移', 'Ctrl', 'c', '退格', '回车']) {
    await keyboard.getByRole('button', { name, exact: true }).tap()
  }
  await expect.poll(() => input).toEqual(['l', 's', ' ', '/', '\t', '\x1b[A', '\x03', '\x7f', '\r'])
  await keyboard.getByRole('button', { name: '收起键盘' }).tap()
  await expect(keyboard).toHaveCount(0)
  expect(await terminal.boundingBox()).toEqual(initial)
  await page.getByRole('button', { name: '键盘', exact: true }).click()
  await expect(keyboard).toBeVisible()
  await page.getByRole('button', { name: '设置', exact: true }).tap()
  await expect(keyboard).toHaveCount(0)
})

test('mouse-emulated touch mode is optional and persists across launches', async ({ page }) => {
  await page.goto('/')
  const settings = page.getByRole('button', { name: '设置', exact: true })
  const toggle = page.getByRole('switch', { name: '触屏模式' })
  await settings.click()
  await expect(toggle).not.toBeChecked()
  await toggle.click()
  await page.reload()
  await settings.click()
  await expect(toggle).toBeChecked()
  await expect(settings).toHaveCSS('cursor', 'none')
  await toggle.click()
  await expect(settings).not.toHaveCSS('cursor', 'none')
})
