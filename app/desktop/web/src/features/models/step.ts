import initialize from 'occt-import-js'
import binary from 'occt-import-js/dist/occt-import-js.wasm?url&inline'

// Supply the packaged WASM bytes directly. Electron's file page disallows network fetches.
export async function step(bytes: Uint8Array, maxTriangles: number) {
  const wasmBinary = Uint8Array.from(atob(binary.slice(binary.indexOf(',') + 1)), c => c.charCodeAt(0))
  const importer = await initialize({ wasmBinary })
  const { success, meshes } = importer.ReadStepFile(bytes, null)
  if (!success || !meshes.length) throw new Error('STEP 文件中没有可预览的实体')
  const count = meshes.reduce((total, mesh) => total + mesh.index.array.length, 0)
  if (count > maxTriangles * 3) throw new Error('STEP 三角面数量过多')
  const result = new Float32Array(count * 3)
  let offset = 0
  for (const mesh of meshes) {
    const positions = mesh.attributes.position.array
    for (const index of mesh.index.array) {
      result[offset++] = positions[3 * index]
      result[offset++] = positions[3 * index + 1]
      result[offset++] = positions[3 * index + 2]
    }
  }
  return result
}
