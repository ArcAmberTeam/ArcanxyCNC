import { Matrix4, Vector3, type BufferGeometry } from 'three'

// Kiosk sessions disable GPU acceleration. Rasterize the Three.js camera projection
// off the UI thread with a depth buffer, including occlusion on concave parts.
export function drawMesh(geometry: BufferGeometry, projection: Matrix4, width: number, height: number) {
  const viewport = new Matrix4().makeScale(width / 2, -height / 2, 1)
    .setPosition(width / 2, height / 2, 0).multiply(projection)
  const position = geometry.getAttribute('position')
  const image = new ImageData(width, height)
  const depth = new Float32Array(width * height).fill(Infinity)
  const a = new Vector3(), b = new Vector3(), c = new Vector3()
  const normal = new Vector3(), light = new Vector3(-0.4, -0.65, -0.7).normalize()
  const vertical = new Vector3()
  const m = viewport.elements
  const zScale = Math.hypot(m[0], m[4], m[8]) / Math.hypot(m[2], m[6], m[10])
  for (let i = 0; i < position.count; i += 3) {
    a.fromBufferAttribute(position, i).applyMatrix4(viewport)
    b.fromBufferAttribute(position, i + 1).applyMatrix4(viewport)
    c.fromBufferAttribute(position, i + 2).applyMatrix4(viewport)
    const left = Math.max(0, Math.ceil(Math.min(a.x, b.x, c.x)))
    const right = Math.min(width - 1, Math.floor(Math.max(a.x, b.x, c.x)))
    const top = Math.max(0, Math.ceil(Math.min(a.y, b.y, c.y)))
    const bottom = Math.min(height - 1, Math.floor(Math.max(a.y, b.y, c.y)))
    if (left > right || top > bottom) continue
    b.sub(a)
    c.sub(a)
    const determinant = b.x * c.y - b.y * c.x
    if (Math.abs(determinant) < 1e-8) continue
    normal.set(b.x, b.y, b.z * zScale).cross(vertical.set(c.x, c.y, c.z * zScale)).normalize()
    if (normal.z > 0) normal.negate()
    const tone = 128 + 92 * normal.dot(light) + 20 * Math.pow(-normal.z, 12)
    for (let y = top; y <= bottom; y++) {
      for (let x = left; x <= right; x++) {
        const u = ((x - a.x) * c.y - (y - a.y) * c.x) / determinant
        const v = ((y - a.y) * b.x - (x - a.x) * b.y) / determinant
        if (u < 0 || v < 0 || u + v > 1) continue
        const z = a.z + u * b.z + v * c.z
        const pixel = y * width + x
        if (z >= depth[pixel]) continue
        depth[pixel] = z
        const offset = 4 * pixel
        image.data[offset] = tone - 10
        image.data[offset + 1] = tone - 2
        image.data[offset + 2] = tone + 8
        image.data[offset + 3] = 255
      }
    }
  }
  return image
}
