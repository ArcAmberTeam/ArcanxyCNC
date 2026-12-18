import { createHash } from 'node:crypto'
import { constants } from 'node:fs'
import { copyFile, lstat, mkdir, open, readdir, realpath } from 'node:fs/promises'
import { extname, join } from 'node:path'
import type { ModelEntry, ModelLibraryBridge } from '../bridge.js'

const sample = '01 Orbit 50'
const demoFile = 'Orbit50-XYZBC.gcode'
const demoDigest = 'cd43caebcc5551b5b0abc3a332f6fcd2e8059d98d84222a1d2c34e7c0bc82d7a'
const formats = ['.stl', '.3mf', '.step', '.stp']
const program = /\.(ngc|nc|gcode)$/i
const photo = /\.(png|jpe?g|webp)$/i
const format = (file: string) => formats.indexOf(extname(file).toLowerCase())
const changed = '模型或加工程序已变化，请返回列表刷新'
const safe = (name: unknown): name is string => typeof name === 'string'
  && !!name && !name.startsWith('.') && !/[\/\\\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]/.test(name)

async function directory(path: string) {
  if (!(await lstat(path)).isDirectory() || await realpath(path) !== path) throw new Error('模型目录无效')
}

//--------//
// BEGIN: ModelLibrary
export class ModelLibrary implements ModelLibraryBridge {
  constructor(readonly root: string) {}

  async initialize(examples?: string) {
    await mkdir(this.root, { recursive: true, mode: 0o700 })
    await directory(this.root)
    if (!examples) return
    const destination = join(this.root, sample)
    const original = ['Orbit50.stl', 'Orbit50.step', 'cover.png']
    let existing = false
    try {
      await mkdir(destination, { mode: 0o700 })
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error
      existing = true
    }
    if (existing) {
      // Upgrade only the original three-file sample. Never merge with user programs.
      await directory(destination)
      const names = await readdir(destination)
      if (names.length !== original.length || !original.every(name => names.includes(name))) return
      const entry = await this.inspect(sample)
      if (!entry || entry.cover !== 'cover.png') return
      await this.verifyDemo(entry.revision)
      const cover = await this.read(sample, entry.revision, entry.cover)
      if (createHash('sha256').update(new Uint8Array(cover)).digest('hex') !== 'bbbc91af9a88772e593a9174753e259374cdfa41548f35e0f857d0164705e21c') return
    }
    for (const name of existing ? [demoFile] : [...original, demoFile]) {
      await copyFile(join(examples, sample, name), join(destination, name), constants.COPYFILE_EXCL)
    }
  }

  private async inspect(name: string): Promise<ModelEntry | undefined> {
    if (!safe(name)) throw new Error('模型名称无效')
    const folder = join(this.root, name)
    await directory(folder)
    const revision = createHash('sha256')
    const models: string[] = [], programs: string[] = [], photos: string[] = []
    let modified = 0
    let emptyProgram = false
    for (const file of (await readdir(folder)).sort()) {
      if (!safe(file) || (format(file) < 0 && !program.test(file) && !photo.test(file))) continue
      const info = await lstat(join(folder, file), { bigint: true })
      if (!info.isFile() || info.nlink !== 1n) continue
      revision.update(JSON.stringify([file, String(info.dev), String(info.ino), String(info.size), String(info.ctimeNs)]))
      modified = Math.max(modified, Number(info.mtimeMs))
      if (program.test(file)) {
        programs.push(file)
        emptyProgram ||= !info.size
      } else if (photo.test(file)) photos.push(file)
      else models.push(file)
    }
    if (!models.length) return
    models.sort((a, b) => format(a) - format(b))
    const issue = !programs.length ? '缺少加工程序（.ngc、.nc 或 .gcode）'
      : programs.length > 1 ? '存在多个加工程序，请仅保留一个'
      : emptyProgram ? '加工程序为空'
      : Buffer.byteLength(join(folder, programs[0])) > 254 ? '加工程序路径过长' : ''
    return { name, orbit: name === sample, revision: revision.digest('hex'), modified, models,
      orbitProgram: name === sample && !issue && programs[0] === demoFile ? demoFile : undefined,
      cover: photos.find(file => /^cover\./i.test(file)) ?? photos[0],
      program: issue || name === sample ? undefined : programs[0], issue }
  }

  async list() {
    await directory(this.root)
    const entries: ModelEntry[] = []
    for (const item of await readdir(this.root, { withFileTypes: true })) {
      if (!item.isDirectory() || !safe(item.name)) continue
      try {
        const entry = await this.inspect(item.name)
        if (entry) entries.push(entry)
      } catch (error) {
        if (!['ENOENT', 'EACCES'].includes((error as NodeJS.ErrnoException).code ?? '')) throw error
      }
    }
    entries.sort((a, b) => Number(b.name === sample) - Number(a.name === sample)
      || b.modified - a.modified || a.name.localeCompare(b.name, 'zh-CN'))
    return { directory: this.root, entries }
  }

  private async current(name: string, revision: string) {
    const entry = await this.inspect(name)
    if (!entry || entry.revision !== revision) throw new Error(changed)
    return entry
  }

  async read(name: string, revision: string, file: string) {
    const entry = await this.current(name, revision)
    if (!safe(file) || (!entry.models.includes(file) && entry.cover !== file)) throw new Error('预览文件无效')
    return this.readVerified(name, revision, file)
  }

  private async readVerified(name: string, revision: string, file: string) {
    const path = join(this.root, name, file)
    const handle = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK)
    try {
      const info = await handle.stat()
      const actual = await lstat(path)
      if (!info.isFile() || info.nlink !== 1 || actual.ino !== info.ino || actual.dev !== info.dev
        || await realpath(path) !== path) throw new Error(changed)
      const limit = file === demoFile ? 1 : photo.test(file) ? 8 : 32
      if (!info.size || info.size > limit * 1024 * 1024) throw new Error(`文件为空或超过 ${limit} MB`)
      const data = new ArrayBuffer(info.size)
      const bytes = new Uint8Array(data)
      let offset = 0
      while (offset < bytes.length) {
        const { bytesRead } = await handle.read(bytes, offset, bytes.length - offset)
        if (!bytesRead) throw new Error(changed)
        offset += bytesRead
      }
      await this.current(name, revision)
      return data
    } finally { await handle.close() }
  }

  async verifyDemo(revision: string, requireFixture = false) {
    const expected = {
      'Orbit50.step': '1efe1c847011caf38e1a41d295b669ebc6342ddec4fe6e83826a93aa2f39d7b7',
      'Orbit50.stl': '010c9f2ed307b61e35c66e02a40b8829052c7de93d6d4ec8de7ed332c6d853ab',
    }
    const entry = await this.current(sample, revision)
    if (entry.models.length !== 2) throw new Error(changed)
    for (const [file, digest] of Object.entries(expected)) {
      const bytes = await this.read(sample, revision, file)
      if (createHash('sha256').update(new Uint8Array(bytes)).digest('hex') !== digest) throw new Error(changed)
    }
    if (requireFixture) {
      if (!entry.orbitProgram) throw new Error('请检查 Orbit 50 分度演示程序')
      const bytes = await this.readVerified(sample, revision, demoFile)
      if (createHash('sha256').update(new Uint8Array(bytes)).digest('hex') !== demoDigest) {
        throw new Error('Orbit 50 分度程序与受控演示路径不符')
      }
    }
  }

  async programPath(name: string, revision: string) {
    const entry = await this.current(name, revision)
    if (entry.orbit) throw new Error('Orbit 50 仅允许通过专用演示入口启动')
    if (!entry.program) throw new Error(entry.issue)
    const path = join(this.root, name, entry.program)
    if (await realpath(path) !== path) throw new Error(changed)
    return path
  }
}
// END: ModelLibrary
//--------//
