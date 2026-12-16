import { test, expect } from '@playwright/test'
import type { TerminalEvent } from '../bridge'

test('the terminal switch works immediately without an account service and persists across reloads', async ({ page }) => {
  const calls: string[] = []
  await page.exposeFunction('recordTerminalCall', (value: string) => calls.push(value))
  await page.addInitScript(() => {
    const record = (window as unknown as { recordTerminalCall: (value: string) => void }).recordTerminalCall
    let receive: ((event: TerminalEvent) => void) | undefined
    window.cncTerminal = {
      setEnabled: enabled => record(String(enabled)),
      async open(id) { record('open'); receive?.({ id, kind: 'data', text: 'desktop@host:~$ ' }) },
      input(id, text) {
        record(text)
        if (text === '\x04') receive?.({ id, kind: 'exit', code: 0 })
      },
      resize: () => {}, consumed: () => {},
      close: () => record('close'),
      onEvent(callback) { receive = callback; return () => { receive = undefined } },
    }
  })
  await page.goto('/')
  const previewBounds = await page.getByRole('region', { name: '预览', exact: true }).boundingBox()
  expect(previewBounds).not.toBeNull()
  const tab = page.getByRole('button', { name: '终端', exact: true })
  const settings = page.getByRole('button', { name: '设置', exact: true })
  const toggle = page.getByRole('switch', { name: '启用终端' })
  await expect(tab).toHaveCount(0)
  await settings.click()
  await toggle.click()
  await expect(tab).toBeVisible()
  expect(calls).not.toContain('open')
  await tab.click()
  const terminal = page.getByRole('region', { name: '系统终端' })
  await expect(page.getByRole('heading', { name: '终端', exact: true })).toBeVisible()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(terminal).toContainText('desktop@host:~$')
  await expect(terminal).toContainText('pa help')
  await expect(terminal).toContainText('███████')
  await expect(terminal).toHaveCSS('background-color', 'rgb(0, 0, 0)')
  expect(await terminal.boundingBox()).toEqual(previewBounds)
  await expect.poll(() => calls.includes('open')).toBe(true)
  await expect(terminal.locator('textarea')).toBeFocused()
  await page.keyboard.press('Tab')
  await expect.poll(() => calls.includes('\t')).toBe(true)
  await page.keyboard.press('Control+d')
  await expect(terminal).toContainText('会话已结束')
  await page.getByRole('button', { name: '重新连接' }).click()
  await expect.poll(() => calls.filter(call => call === 'open')).toHaveLength(2)
  await settings.click()
  await expect.poll(() => calls.includes('close')).toBe(true)
  await tab.click()
  await expect.poll(() => calls.filter(call => call === 'open')).toHaveLength(3)
  await expect(terminal).toContainText('pa help')
  expect((await terminal.textContent())?.match(/pa help/g)).toHaveLength(1)
  await page.reload()
  await expect(tab).toBeVisible()
  await settings.click()
  await expect(toggle).toBeChecked()
  await toggle.click()
  await expect(tab).toHaveCount(0)
  await page.reload()
  await expect(tab).toHaveCount(0)
})
