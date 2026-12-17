import { unzipSync } from 'fflate'
import { SaxesParser } from 'saxes'
import { Matrix4, Vector3 } from 'three'

interface Instance { key: string; transform: Matrix4 }
interface Part { vertices: number[]; indices: number[]; children: Instance[] }

// Parse geometry in the worker without a DOM, external relationships or texture requests.
export function threeMF(bytes: Uint8Array, maxTriangles: number) {
  let budget = 64 * 1024 * 1024
  const files = unzipSync(bytes, { filter: file => {
    if (!/^3D\/.+\.model$/i.test(file.name)) return false
    budget -= file.originalSize
    if (budget < 0) throw new Error('3MF 解压后超过 64 MB')
    return true
  } })
  const names = Object.keys(files)
  const root = names.find(name => /^3D\/3dmodel\.model$/i.test(name))
    ?? names.find(name => /^3D\/[^/]+\.model$/i.test(name))
  const parts = new Map<string, Part>()
  const build: Instance[] = []
  const invalid = () => new Error('3MF 网格或装配引用无效')
  for (const path of names) {
    let part: Part | undefined
    const parser = new SaxesParser()
    parser.on('doctype', () => { throw invalid() })
    parser.on('opentag', tag => {
      const a = tag.attributes
      const name = tag.name.split(':').pop()
      if (name === 'object') {
        const key = path + '#' + a.id
        if (!a.id || parts.has(key)) throw invalid()
        part = { vertices: [], indices: [], children: [] }
        parts.set(key, part)
      } else if (name === 'vertex' && part) {
        part.vertices.push(Number(a.x), Number(a.y), Number(a.z))
      } else if (name === 'triangle' && part) {
        part.indices.push(Number(a.v1), Number(a.v2), Number(a.v3))
      } else if (name === 'component' || (name === 'item' && path === root)) {
        const target = (a['p:path'] || path).replace(/^\//, '')
        const transform = new Matrix4()
        if (a.transform) {
          const v = a.transform.trim().split(/\s+/).map(Number)
          if (v.length !== 12 || !v.every(Number.isFinite)) throw invalid()
          transform.set(v[0], v[3], v[6], v[9], v[1], v[4], v[7], v[10], v[2], v[5], v[8], v[11], 0, 0, 0, 1)
        }
        const instance = { key: target + '#' + a.objectid, transform }
        if (name === 'item') build.push(instance)
        else if (part) part.children.push(instance)
      }
    })
    parser.on('closetag', tag => { if (tag.name.split(':').pop() === 'object') part = undefined })
    parser.write(new TextDecoder().decode(files[path])).close()
  }

  const meshes: Array<{ part: Part; matrix: Matrix4 }> = []
  let count = 0, instances = 0
  function collect(instance: Instance, parent: Matrix4, depth: number) {
    const part = parts.get(instance.key)
    if (!part || depth > 32 || ++instances > 10000) throw invalid()
    const matrix = parent.clone().multiply(instance.transform)
    count += part.indices.length
    if (count > maxTriangles * 3) throw new Error('3MF 三角面数量过多')
    meshes.push({ part, matrix })
    for (const child of part.children) collect(child, matrix, depth + 1)
  }
  for (const item of build) collect(item, new Matrix4(), 0)
  const result = new Float32Array(count * 3)
  const point = new Vector3()
  let offset = 0
  for (const { part, matrix } of meshes) {
    for (const index of part.indices) {
      if (!Number.isInteger(index) || index < 0 || 3 * index >= part.vertices.length) throw invalid()
      point.fromArray(part.vertices, index * 3).applyMatrix4(matrix).toArray(result, offset)
      offset += 3
    }
  }
  return result
}
