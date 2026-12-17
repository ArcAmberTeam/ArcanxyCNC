import { test, expect, type Page } from '@playwright/test'
import type { AxisCount, AxisOperation, AxisProfileStatus } from '../bridge'

async function connect(page: Page, axes = ['X', 'Y', 'Z', 'B', 'C'], overview = false, feedLimit = 600) {
  await page.addInitScript(({ enabledAxes, feedLimit }) => {
    const calls: unknown[] = []
    const listeners = new Set<(state: unknown) => void>()
    let state = {
      serviceConnected: true, connected: true, canJog: true, jogMode: 'world', canSetPower: true, powered: true, canEstop: true, estop: false, jogging: false,
      axes: Object.fromEntries(enabledAxes.map(axis => [axis, { maxFeed: feedLimit, unit: 'ABC'.includes(axis) ? 'deg' : 'mm' }])),
      activeAxes: enabledAxes.map(name => ({ name, unit: 'ABC'.includes(name) ? 'deg' : 'mm',
        min: name === 'X' ? 0 : -10, max: name === 'X' ? null : 10, maxFeed: feedLimit })),
      readings: { spindleRpm: 784, spindleTarget: 800, spindleDirection: 0, spindleMin: 100, spindleMax: 3000,
        canForward: true, canReverse: true, canStopSpindle: true, flood: false, canSetFlood: true,
        feedRatio: 1, feedMax: 1.5, canSetFeed: true, workSystem: 'G54', rtcpModel: null, rtcpGeometry: {},
        position: Object.fromEntries(enabledAxes.map((axis, i) => [axis, i * 10])) },
      reason: '', error: '', commandState: 'idle',
    }
    function publish(jogging: boolean) {
      state = { ...state, jogging, canJog: !jogging }
      listeners.forEach(listener => listener(state))
    }
    Object.assign(window, {
      controlTestCalls: calls,
      setRotaryTargets: () => {
        for (const axis of ['B', 'C']) Object.assign(state.axes[axis], { jogTarget: 5, maxFeed: 300 })
        publish(false)
      },
      showManualHome: () => {
        Object.assign(state, { manualHomingAxes: ['B', 'C'], jogMode: 'joint', canConfirmManualHome: true, canCancelManualHome: true })
        publish(false)
      },
      cncControl: {
        getState: async () => state,
        finishManualHome: async (decision: string) => {
          calls.push({ decision })
          Object.assign(state, { manualHomingAxes: [] })
          publish(false)
        },
        onState: (listener: (state: unknown) => void) => { listeners.add(listener); return () => listeners.delete(listener) },
        startJog: async (request: unknown) => { calls.push(request); publish(true) },
        stopJog: () => { calls.push('stop'); publish(false) },
        setSpindle: async (direction: number, rpm?: number) => { calls.push({ direction, rpm }) },
        setFlood: async (enabled: boolean) => { calls.push({ enabled }) },
        setFeedOverride: async (ratio: number) => { calls.push({ ratio }) },
        setPower: async (enabled: boolean) => {
          calls.push({ power: enabled })
          state = { ...state, powered: enabled, canJog: enabled }
          listeners.forEach(listener => listener(state))
        },
        heartbeat: () => {},
        emergencyStop: async () => { calls.push('estop') },
      },
    })
  }, { enabledAxes: axes, feedLimit })
  await page.goto('/')
  await page.getByRole('button', { name: '控制', exact: true }).click()
  if (!overview) await page.getByRole('button', { name: /^移动控制/ }).click()
}

test('configured rotary jogging is distinct from manual alignment speed', async ({ page }) => {
  await connect(page)
  await page.evaluate(() => (window as unknown as { setRotaryTargets(): void }).setRotaryTargets())
  await expect(page.getByText('5 °/s', { exact: true })).toBeVisible()
  for (const axis of ['B', 'C']) {
    await page.getByRole('button', { name: axis + ' 轴正向' }).focus()
    await page.keyboard.down('Space')
    await page.keyboard.up('Space')
    const calls = await page.evaluate(() => (window as unknown as { controlTestCalls: unknown[] }).controlTestCalls)
    expect(calls.slice(-2)).toEqual([{ axis, direction: 1, feedRate: 300 }, 'stop'])
  }
})

for (const feedLimit of [30, 600, 900, 1200]) {
  test(`linear jogging requests 900 mm/min within the ${feedLimit} mm/min machine limit`, async ({ page }) => {
    await connect(page, ['X', 'Y', 'Z'], false, feedLimit)
    await page.getByRole('button', { name: 'Z 轴正向' }).focus()
    await page.keyboard.down('Space')
    await page.keyboard.up('Space')
    const calls = await page.evaluate(() => (window as unknown as { controlTestCalls: unknown[] }).controlTestCalls)
    expect(calls.slice(-2)).toEqual([{ axis: 'Z', direction: 1, feedRate: Math.min(900, feedLimit) }, 'stop'])
  })
}

test('manual power control uses explicit enable and disable without homing', async ({ page }) => {
  await connect(page, ['X', 'Y', 'Z'])
  await page.getByRole('button', { name: '关闭使能', exact: true }).click()
  await expect(page.getByRole('button', { name: 'X 轴正向' })).toBeDisabled()
  await page.getByRole('button', { name: '使能', exact: true }).click()
  await expect(page.getByRole('button', { name: 'X 轴正向' })).toBeEnabled()
  const calls = await page.evaluate(() => (window as unknown as { controlTestCalls: unknown[] }).controlTestCalls)
  expect(calls.filter(value => typeof value === 'object' && value !== null)).toEqual([{ power: false }, { power: true }])
})

test('manual overview fits its cards to the frame and gives spare height to coordinates', async ({ page }) => {
  await page.setViewportSize({ width: 1152, height: 864 })
  await connect(page, ['X', 'Y', 'Z', 'B', 'C'], true)
  const spindle = page.locator('section.readout').filter({ has: page.getByRole('heading', { name: '主轴' }) })
  const coordinates = page.locator('section.readout').filter({ has: page.getByRole('heading', { name: '工件坐标' }) })
  const motion = page.getByRole('button', { name: '移动控制', exact: true })
  const axes = page.getByRole('button', { name: '轴配置', exact: true })
  for (const card of [spindle, coordinates, motion, axes]) {
    await expect(card).toHaveCSS('padding', '12px 18px')
    await expect(card).toHaveCSS('border-radius', '25px')
    await expect(card).toHaveCSS('background-color', 'rgba(255, 255, 255, 0.78)')
  }
  const shortHeight = (await coordinates.boundingBox())!.height
  await page.setViewportSize({ width: 1152, height: 1200 })
  expect((await coordinates.boundingBox())!.height).toBeGreaterThan(shortHeight)
  const frame = (await page.getByRole('region', { name: '手动控制' }).boundingBox())!
  const first = (await spindle.boundingBox())!
  const last = (await axes.boundingBox())!
  expect(first.x - frame.x).toBeCloseTo(7, 0)
  expect(first.y - frame.y).toBeCloseTo(7, 0)
  expect(frame.y + frame.height - last.y - last.height).toBeCloseTo(7, 0)
  const rows = coordinates.locator('dl > div')
  for (const row of await rows.all()) {
    await expect(row).toHaveCSS('border-top-width', '0px')
    await expect(row).toHaveCSS('border-bottom-width', '0px')
  }
  expect((await rows.first().boundingBox())!.height).toBeLessThanOrEqual(56)
})

test('browser preview stays offline', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('status')).toHaveText('-')
  await page.getByRole('button', { name: '启动', exact: true }).click()
  const prompt = page.getByRole('dialog', { name: '请先选择加工程序' })
  await expect(prompt).toBeVisible()
  await prompt.getByRole('button', { name: '确定' }).click()
  const illustration = page.getByRole('img', { name: '五轴机床示意图' })
  await expect(illustration).toHaveCount(0)
  await page.getByRole('button', { name: '控制', exact: true }).click()
  await expect(illustration).toBeVisible()
  await expect(page.getByRole('button', { name: 'X 轴正向' })).toHaveCount(0)
  await expect(page.getByRole('heading', { name: '主轴' })).toBeVisible()
  await expect(page.getByLabel('主轴反馈转速')).toHaveText('- RPM')
  await expect(page.getByRole('button', { name: '正转', exact: true })).toBeDisabled()
  await expect(page.getByRole('switch', { name: '冷却系统' })).toBeDisabled()
  await expect(page.getByRole('slider', { name: '进给倍率' })).toBeDisabled()
  await expect(page.getByRole('heading', { name: '工件坐标' })).toBeVisible()
  await expect(page.getByRole('button', { name: '移动控制', exact: true })).toBeDisabled()
  await expect(page.getByRole('button', { name: '轴配置', exact: true })).toBeDisabled()
  await expect(page.getByRole('button', { name: '状态未知', exact: true })).toBeDisabled()
})

test('manual spindle and coolant controls use explicit operator input', async ({ page }) => {
  await connect(page, ['X', 'Y', 'Z'], true)
  await expect(page.getByLabel('主轴反馈转速')).toContainText('784')
  const input = page.getByRole('spinbutton', { name: '目标 RPM' })
  await expect(input).toHaveValue('800')
  await input.fill('900')
  const calls = () => page.evaluate(() => (window as unknown as { controlTestCalls: unknown[] }).controlTestCalls)
  expect(await calls()).not.toContainEqual({ direction: 1, rpm: 900 })
  await page.getByRole('button', { name: '正转', exact: true }).click()
  await page.getByRole('button', { name: '停止主轴' }).click()
  await page.getByRole('switch', { name: '冷却系统' }).click()
  expect(await calls()).toContainEqual({ direction: 1, rpm: 900 })
  expect(await calls()).toContainEqual(expect.objectContaining({ direction: 0 }))
  expect(await calls()).toContainEqual({ enabled: true })
})

test.describe('touch editing', () => {
  test.use({ hasTouch: true })
  test('the number pad edits the draft without sending a command or covering the stop button', async ({ page }) => {
    await connect(page, ['X', 'Y', 'Z'], true)
    const rpm = page.getByRole('spinbutton', { name: '目标 RPM' })
    const pad = page.getByRole('group', { name: '数字键盘' })
    const key = (name: string) => pad.getByRole('button', { name, exact: true })
    await rpm.click()
    await expect(pad).toHaveCount(0)
    await rpm.tap()
    await expect(pad).toBeInViewport({ ratio: 1 })
    await expect(key('±')).toBeDisabled()
    await expect(rpm).toHaveCSS('cursor', 'none')
    const stop = page.getByRole('button', { name: '未急停', exact: true })
    expect((await stop.boundingBox())!.x + (await stop.boundingBox())!.width).toBeLessThan((await pad.boundingBox())!.x)
    for (const digit of ['9', '0', '0', '.', '5']) await key(digit).tap()
    await expect(rpm).toHaveValue('800')
    await expect(pad.getByLabel('待输入数值')).toHaveText('900.5')
    await page.screenshot({ path: test.info().outputPath('number-pad.png') })
    await key('完成').tap()
    await expect(rpm).toHaveValue('900.5')
    await rpm.tap()
    await key('清空').tap()
    await key('取消输入').tap()
    await expect(rpm).toHaveValue('900.5')
    const calls = await page.evaluate(() => (window as unknown as { controlTestCalls: unknown[] }).controlTestCalls)
    expect(calls.filter(item => typeof item === 'object')).toEqual([])
    await page.mouse.move(25, 25)
    await expect(rpm).not.toHaveCSS('cursor', 'none')
  })
})

test('axis directions map to the requested controls and mouse release stops', async ({ page }) => {
  await connect(page)
  for (const [axis, direction, label] of [
    ['X', -1, 'X 轴负向'], ['Y', 1, 'Y 轴正向'], ['Z', -1, 'Z 轴负向'], ['B', 1, 'B 轴正向'], ['C', -1, 'C 轴负向'],
  ] as const) {
    const button = page.getByRole('button', { name: label })
    const box = await button.boundingBox()
    await page.mouse.move(box!.x + box!.width / 2, box!.y + box!.height / 2)
    await page.mouse.down()
    await expect(button).toHaveAttribute('aria-pressed', 'true')
    await page.mouse.up()
    await expect(button).toHaveAttribute('aria-pressed', 'false')
    const calls = await page.evaluate(() => (window as unknown as { controlTestCalls: unknown[] }).controlTestCalls)
    expect(calls).toContainEqual({ axis, direction, feedRate: 'BC'.includes(axis) ? 30 : 600 })
    expect(calls.at(-1)).toBe('stop')
  }
})

test('XY controls place X vertically and Y horizontally with matching commands', async ({ page }) => {
  await connect(page, ['X', 'Y', 'Z'])
  const pad = page.getByRole('group', { name: 'XY 轴点动', exact: true })
  for (const [position, axis, direction, label] of [
    ['up', 'X', 1, 'X 轴正向'], ['down', 'X', -1, 'X 轴负向'],
    ['left', 'Y', -1, 'Y 轴负向'], ['right', 'Y', 1, 'Y 轴正向'],
  ] as const) {
    const button = pad.locator(`.jog-${position}`)
    await expect(button).toHaveAccessibleName(label)
    await button.focus()
    await page.keyboard.down('Space')
    await page.keyboard.up('Space')
    const calls = await page.evaluate(() => (window as unknown as { controlTestCalls: unknown[] }).controlTestCalls)
    expect(calls.slice(-2)).toEqual([{ axis, direction, feedRate: 600 }, 'stop'])
  }
})

test('long pointer and keyboard holds keep one jog active until release', async ({ page }) => {
  await connect(page, ['X', 'Y', 'Z'])
  const button = page.getByRole('button', { name: 'X 轴正向' })
  const calls = () => page.evaluate(() => (window as unknown as { controlTestCalls: unknown[] }).controlTestCalls)
  for (const input of ['pointer', 'keyboard']) {
    const before = (await calls()).length
    if (input === 'pointer') {
      const box = await button.boundingBox()
      await page.mouse.move(box!.x + box!.width / 2, box!.y + box!.height / 2)
      await page.mouse.down()
    } else {
      await button.focus()
      await page.keyboard.down('Space')
      await page.keyboard.down('Space')
    }
    await page.waitForTimeout(1200)
    await expect(button).toHaveAttribute('aria-pressed', 'true')
    expect((await calls()).slice(before)).toEqual([{ axis: 'X', direction: 1, feedRate: 600 }])
    if (input === 'pointer') await page.mouse.up()
    else await page.keyboard.up('Space')
    await expect(button).toHaveAttribute('aria-pressed', 'false')
    expect((await calls()).slice(before)).toEqual([{ axis: 'X', direction: 1, feedRate: 600 }, 'stop'])
  }
})

test('dragging out, keyboard release, and switching sections cancel a hold', async ({ page }) => {
  await connect(page)
  const button = page.getByRole('button', { name: 'X 轴正向' })
  const box = await button.boundingBox()
  await page.mouse.move(box!.x + box!.width / 2, box!.y + box!.height / 2)
  await page.mouse.down()
  await page.mouse.move(box!.x + box!.width + 20, box!.y)
  await expect(button).toHaveAttribute('aria-pressed', 'false')
  await page.mouse.up()
  await button.focus()
  await page.keyboard.down('Space')
  await expect(button).toHaveAttribute('aria-pressed', 'true')
  await page.keyboard.up('Space')
  await expect(button).toHaveAttribute('aria-pressed', 'false')
  await page.keyboard.down('Enter')
  await page.getByRole('button', { name: '设置', exact: true }).click()
  await page.keyboard.up('Enter')
  const calls = await page.evaluate(() => (window as unknown as { controlTestCalls: unknown[] }).controlTestCalls)
  expect(calls.at(-1)).toBe('stop')
})

test('three-axis machines omit rotary controls and estop is wired', async ({ page }) => {
  await connect(page, ['X', 'Y', 'Z'])
  await expect(page.getByRole('button', { name: 'B 轴正向' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'C 轴负向' })).toHaveCount(0)
  await page.getByRole('button', { name: '未急停', exact: true }).click()
  const calls = await page.evaluate(() => (window as unknown as { controlTestCalls: unknown[] }).controlTestCalls)
  expect(calls).toContain('estop')
})

test('offline setup saves a profile without requesting machine activation', async ({ page }) => {
  await page.addInitScript(() => {
    const writes: unknown[] = []
    Object.assign(window, { setupWrites: writes })
    window.cncAxisProfiles = {
      status: async () => ({
        setup: true, selected_axis_count: 3, configured_axis_count: null, operation: null,
        profiles: [
          { axis_count: 3, axes: 'XYZ', available: false, reason: '' },
          { axis_count: 4, axes: 'XYZC', available: false, reason: '' },
          { axis_count: 5, axes: 'XYZBC', available: false, reason: '' },
        ],
      }),
      read: async count => ({ revision: 'original', values: { axes: count === 3 ? 'XYZ' : 'XYZBC' } }),
      save: async (count, revision, changes) => {
        writes.push({ count, revision, changes })
        return { revision: 'next', values: { axes: 'XYZBC', ...changes } }
      },
      request: async () => { throw new Error('Setup must never activate a machine') },
    }
  })
  await connect(page, ['X', 'Y', 'Z'])
  await page.getByRole('button', { name: '轴配置', exact: true }).click()
  const picker = page.getByRole('button', { name: /^轴方案/ })
  await expect(picker).toContainText('三轴')
  await picker.click()
  await page.getByRole('menuitemradio', { name: /五轴/ }).click()
  await page.getByText('Mesa 网卡与电机通道').click()
  await page.getByLabel('Mesa 型号').selectOption('7i92')
  await page.getByLabel('步进通道数量').fill('5')
  await page.getByLabel('X 最大速度').fill('180')
  await page.getByText('X 轴传动与回零').click()
  await page.getByLabel('X 驱动通道').fill('2')
  await page.getByRole('button', { name: '保存参数' }).click()
  await expect(page.getByText('启动配置已保存，已生成 INI 和 HAL 文件')).toBeVisible()
  expect(await page.evaluate(() => (window as unknown as { setupWrites: unknown[] }).setupWrites)).toEqual([{
    count: 5, revision: 'original', changes: { 'mesa.model': '7i92', 'mesa.stepgens': '5', 'X.maxFeed': '180', 'X.drive': '2' },
  }])
})

test('axis configuration keeps written profiles separate from controller feedback', async ({ page }) => {
  await page.addInitScript(() => {
    const requests: AxisCount[] = []
    Object.assign(window, { profileRequests: requests })
    const status: AxisProfileStatus = {
      profiles: [
        { axis_count: 3, axes: 'XYZ', available: true, reason: '' },
        { axis_count: 4, axes: 'XYZC', available: false, reason: '缺少旋转轴参数' },
        { axis_count: 5, axes: 'XYZAC', available: true, reason: '' },
      ], configured_axis_count: 3, operation: null,
    }
    const documents: Record<AxisCount, Record<string, string>> = {
      3: { 'X.min': '0', 'X.maxFeed': '300' }, 4: {}, 5: { 'A.maxFeed': '75' },
    }
    window.cncAxisProfiles = {
      read: async count => ({ revision: 'initial', values: { ...documents[count] } }),
      save: async (count, revision, changes) => {
        if (revision !== 'initial' || count !== 5) throw new Error('方案版本错误')
        Object.assign(documents[count], changes)
        return { revision: 'saved', values: { ...documents[count] } }
      },
      status: async () => structuredClone(status),
      request: async count => {
        requests.push(count)
        const accepted: AxisOperation = { phase: 'scheduled', axis_count: count, started_at: 1, message: '' }
        status.operation = accepted
        return accepted
      },
    }
    Object.assign(window, { finishProfile: () => {
      status.configured_axis_count = 5
      status.operation = { ...status.operation!, phase: 'configured' }
    } })
  })
  await connect(page, ['X', 'Y', 'Z'])
  await page.getByRole('button', { name: '轴配置', exact: true }).click()
  const parameters = page.getByRole('table', { name: '轴参数', exact: true })
  await expect(parameters.getByRole('spinbutton', { name: 'X 软限位下限' })).toHaveValue('0')
  await expect(parameters.getByRole('spinbutton', { name: 'X 软限位上限' })).toHaveValue('')
  await expect(parameters.getByRole('spinbutton', { name: 'X 最大速度' })).toHaveValue('300')
  const picker = page.getByRole('button', { name: /^轴方案/ })
  await expect(picker).toContainText('三轴')
  await picker.click()
  await expect(page.getByRole('menuitemradio', { name: /三轴/ })).toBeChecked()
  await expect(page.getByRole('menuitemradio', { name: /四轴/ })).toBeEnabled()
  await expect(page.getByRole('menuitemradio', { name: /四轴/ })).toHaveAccessibleDescription('缺少旋转轴参数')
  await page.getByRole('menuitemradio', { name: /五轴/ }).click()
  await expect(picker).toContainText('五轴 · XYZAC')
  await expect(page.getByRole('menu')).toHaveCount(0)
  const requests = () => page.evaluate(() => (window as unknown as { profileRequests: number[] }).profileRequests)
  expect(await requests()).toEqual([5])
  const save = page.getByRole('button', { name: '保存参数', exact: true })
  await expect(save).toBeDisabled()
  await expect(page.getByRole('status')).toHaveText('五轴方案已提交，等待切换。')
  await page.evaluate(() => (window as unknown as { finishProfile(): void }).finishProfile())
  await expect(page.getByRole('status')).toHaveText('五轴方案已写入。')
  await expect(parameters.getByRole('rowheader')).toHaveText(['X', 'Y', 'Z', 'A', 'C'])
  const velocity = parameters.getByRole('spinbutton', { name: 'A 最大速度' })
  await expect(velocity).toHaveValue('75')
  const travel = parameters.getByRole('spinbutton', { name: 'A 实测行程' })
  await travel.fill('0')
  await save.click()
  await expect(page.getByRole('alert')).toContainText('A 实测行程')
  await travel.fill('180')
  await velocity.fill('90')
  await save.click()
  await expect(page.getByText('轴参数已保存', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: '刷新状态' }).click()
  await expect(velocity).toHaveValue('90')
  await expect(travel).toHaveValue('180')
  await page.getByRole('button', { name: '返回移动控制' }).click()
  await expect(page.getByRole('button', { name: 'A 轴正向' })).toHaveCount(0)
  expect(await requests()).toEqual([5])
})

test('the XYZAC profile exposes A and C jog controls', async ({ page }) => {
  await connect(page, ['X', 'Y', 'Z', 'A', 'C'])
  const a = page.getByRole('button', { name: 'A 轴正向' })
  await a.focus()
  await page.keyboard.press('Space')
  await expect(page.getByRole('button', { name: 'C 轴负向' })).toBeEnabled()
  await expect(page.getByRole('button', { name: 'B 轴正向' })).toHaveCount(0)
  const calls = await page.evaluate(() => (window as unknown as { controlTestCalls: unknown[] }).controlTestCalls)
  expect(calls).toContainEqual({ axis: 'A', direction: 1, feedRate: 30 })
})

test('a failed profile status read disables applying and can be refreshed', async ({ page }) => {
  await page.addInitScript(() => {
    let reads = 0
    window.cncAxisProfiles = {
      read: async () => ({revision: 'v1', values: {}}),
      save: async () => { throw new Error('不应保存配置') },
      status: async () => {
        if (++reads === 2) throw new Error('轴配置服务暂不可用')
        return {
          profiles: [
            { axis_count: 3, axes: 'XYZ', available: true, reason: '' },
            { axis_count: 4, axes: 'XYZC', available: true, reason: '' },
            { axis_count: 5, axes: 'XYZAC', available: true, reason: '' },
          ], configured_axis_count: 3, operation: null,
        }
      },
      request: async () => { throw new Error('不应提交配置') },
    }
  })
  await page.goto('/')
  await page.getByRole('button', { name: '控制', exact: true }).click()
  await page.getByRole('button', { name: '轴配置', exact: true }).click()
  const refresh = page.getByRole('button', { name: '刷新状态' })
  const save = page.getByRole('button', { name: '保存参数', exact: true })
  await expect(save).toBeEnabled()
  await refresh.click()
  await expect(page.getByRole('alert')).toHaveText('轴配置服务暂不可用')
  await expect(save).toBeDisabled()
  await refresh.click()
  await expect(save).toBeEnabled()
  await expect(page.getByRole('alert')).toHaveCount(0)
})

test('manual home holds one rotary joint and waits for explicit zero confirmation', async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 600 })
  await connect(page)
  const dialog = page.getByRole('dialog', { name: '手动回零轴' })
  await expect(dialog).toHaveCount(0)
  await page.evaluate(() => (window as unknown as { showManualHome(): void }).showManualHome())
  await expect(dialog).toBeVisible()
  await expect(dialog.getByRole('group')).toHaveCount(2)
  const confirm = dialog.getByRole('button', { name: '确认', exact: true })
  for (const axis of ['B', 'C']) {
    const key = dialog.getByRole('button', { name: axis + ' 轴负向微调' })
    await key.focus()
    await page.keyboard.down('Space')
    await expect(confirm).toBeDisabled()
    await page.keyboard.up('Space')
    await expect(confirm).toBeEnabled()
  }
  await confirm.click()
  await expect(dialog).toHaveCount(0)
  const calls = await page.evaluate(() => (window as unknown as { controlTestCalls: unknown[] }).controlTestCalls)
  expect(calls.slice(-5)).toEqual([
    { axis: 'B', direction: -1, feedRate: 30 }, 'stop',
    { axis: 'C', direction: -1, feedRate: 30 }, 'stop', { decision: 'confirm' },
  ])
})
