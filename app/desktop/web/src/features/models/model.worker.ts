import { BufferAttribute, BufferGeometry, Matrix4 } from 'three'
import { STLLoader } from 'three/addons/loaders/STLLoader.js'
import { threeMF } from './three-mf'
import { drawMesh } from './raster'

const maxTriangles = 700000
let geometry: BufferGeometry

async function load(file: string, data: ArrayBuffer) {
  let mesh: BufferGeometry
  if (/\.stl$/i.test(file)) {
    const size = data.byteLength
    if (size < 84 || (84 + new DataView(data).getUint32(80, true) * 50 !== size
      && !new TextDecoder().decode(data.slice(0, 10)).includes('solid'))) throw new Error('STL 数据不完整')
    mesh = new STLLoader().parse(data)
  } else {
    const bytes = new Uint8Array(data)
    const vertices = /\.3mf$/i.test(file) ? threeMF(bytes, maxTriangles)
      : await (await import('./step')).step(bytes, maxTriangles)
    mesh = new BufferGeometry().setAttribute('position', new BufferAttribute(vertices, 3))
  }
  const position = mesh.getAttribute('position')
  if (!position.count || position.count % 3 || position.count > maxTriangles * 3
    || !position.array.every(Number.isFinite)) throw new Error('模型网格无效或过大')
  mesh.center()
  mesh.computeBoundingSphere()
  const radius = mesh.boundingSphere!.radius
  if (!Number.isFinite(radius) || radius <= 0) throw new Error('模型尺寸无效')
  return mesh.scale(1 / radius, 1 / radius, 1 / radius)
}

self.onmessage = async ({ data }) => {
  try {
    if (data.file) geometry = await load(data.file, data.bytes)
    const image = drawMesh(geometry, new Matrix4().fromArray(data.matrix), data.width, data.height)
    self.postMessage({ image }, { transfer: [image.data.buffer] })
  } catch (error) {
    self.postMessage({ error: error instanceof Error ? error.message : '模型解析失败' })
  }
}
