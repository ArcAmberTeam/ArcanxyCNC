import assert from 'node:assert/strict'
import { mkdir, mkdtemp, readFile, rm, symlink, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { test } from 'node:test'
import { ModelLibrary } from './model-library.js'

test('model folders bind previews and a unique program to a revision', async t => {
  const base = await mkdtemp(join(tmpdir(), 'cnc-models-'))
  t.after(() => rm(base, { force: true, recursive: true }))
  const root = join(base, '3dlist')
  const library = new ModelLibrary(root)
  await library.initialize()
  const folder = join(root, '夹具')
  await mkdir(folder)
  await writeFile(join(folder, 'part.STL'), 'mesh')
  await writeFile(join(folder, 'solid.stp'), 'solid')
  await writeFile(join(folder, 'cover.jpg'), 'photo')
  await writeFile(join(base, 'other.nc'), 'M2')
  await symlink(base, join(root, 'other'))
  await symlink(join(base, 'other.nc'), join(folder, 'link.nc'))
  const entries = (await library.list()).entries
  assert.equal(entries.length, 1)
  const part = entries[0]
  assert.deepEqual(part.models, ['part.STL', 'solid.stp'])
  assert.equal(part.cover, 'cover.jpg')
  assert.equal(part.program, undefined)
  await assert.rejects(library.programPath(part.name, part.revision))
  await assert.rejects(library.read('..', part.revision, 'other.nc'))
  await assert.rejects(library.read(part.name, part.revision, '../other.nc'))
  const file = join(folder, 'toolpath.GCODE')
  await writeFile(file, 'M2')
  await assert.rejects(library.programPath(part.name, part.revision))
  const { revision } = (await library.list()).entries[0]
  assert.equal(await library.programPath(part.name, revision), file)
  await assert.rejects(library.read(part.name, revision, 'toolpath.GCODE'))
  assert.equal(new TextDecoder().decode(await library.read(part.name, revision, 'part.STL')), 'mesh')
  await writeFile(file, 'M30')
  await assert.rejects(library.programPath(part.name, revision))
  await writeFile(join(folder, 'second.ngc'), 'M2')
  assert.match((await library.list()).entries[0].issue, /多个/)
})

test('the installed sample stays isolated from program loading and is never overwritten', async t => {
  const base = await mkdtemp(join(tmpdir(), 'cnc-example-'))
  t.after(() => rm(base, { force: true, recursive: true }))
  const library = new ModelLibrary(join(base, '3dlist'))
  const samples = resolve('../../../3dlist')
  await library.initialize(samples)
  const [sample] = (await library.list()).entries
  assert.equal(sample.orbit, true)
  assert.deepEqual(sample.models, ['Orbit50.stl', 'Orbit50.step'])
  assert.equal(sample.cover, 'cover.png')
  assert.equal(sample.program, undefined)
  assert.equal(sample.orbitProgram, 'Orbit50-XYZBC.gcode')
  await library.verifyDemo(sample.revision, true)
  await assert.rejects(library.programPath(sample.name, sample.revision))
  await assert.rejects(library.read(sample.name, sample.revision, 'Orbit50-XYZBC.gcode'))
  await writeFile(join(library.root, sample.name, 'example.nc'), 'M2')
  await writeFile(join(library.root, sample.name, 'Orbit50.stl'), 'replacement')
  await library.initialize(samples)
  const [changed] = (await library.list()).entries
  await assert.rejects(library.verifyDemo(changed.revision))
  await assert.rejects(library.programPath(sample.name, changed.revision))
})

test('only an unchanged legacy Orbit folder receives the index file and edits fail verification', async t => {
  const base = await mkdtemp(join(tmpdir(), 'cnc-legacy-'))
  t.after(() => rm(base, { force: true, recursive: true }))
  const library = new ModelLibrary(join(base, '3dlist'))
  const samples = resolve('../../../3dlist')
  await library.initialize(samples)
  const program = join(library.root, '01 Orbit 50', 'Orbit50-XYZBC.gcode')
  await rm(program)
  const [legacy] = (await library.list()).entries
  await library.verifyDemo(legacy.revision)
  await assert.rejects(library.verifyDemo(legacy.revision, true))
  await library.initialize(samples)
  const [restored] = (await library.list()).entries
  await library.verifyDemo(restored.revision, true)
  await writeFile(program, 'M2')
  await library.initialize(samples)
  assert.equal(await readFile(program, 'utf8'), 'M2')
  const [edited] = (await library.list()).entries
  await assert.rejects(library.verifyDemo(edited.revision, true), /不符/)
  await rm(program)
  await writeFile(join(library.root, legacy.name, 'other.nc'), 'M2')
  await library.initialize(samples)
  await assert.rejects(readFile(program), { code: 'ENOENT' })
})
