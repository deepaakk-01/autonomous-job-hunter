export const PARTICLE_COUNT = 360

export const NODE_POSITIONS = Array.from({ length: 6 }, (_, index) => {
  const angle = Math.PI / 2 - index * Math.PI / 3
  return [Math.cos(angle) * 1.85, Math.sin(angle) * 1.51, 0.25 * Math.cos(index * 2)]
})

export function buildNeuralBuffers(count) {
  const points = new Float32Array(count * 3)
  const edges = []
  const goldenAngle = Math.PI * (3 - Math.sqrt(5))
  for (let i = 0; i < count; i++) {
    const y = 1 - 2 * (i + 0.5) / count
    const band = Math.sqrt(1 - y * y)
    const radius = 0.76 + 0.49 * ((i * 73 % 101) / 100)
    points.set([
      radius * band * Math.cos(i * goldenAngle),
      radius * y,
      radius * band * Math.sin(i * goldenAngle),
    ], i * 3)
  }

  for (let i = 0; i < count; i += 2) {
    const a = i * 3
    let nearest = -1
    let distance = 0.32 ** 2
    for (let j = i + 1; j < count; j++) {
      const b = j * 3
      const squared = (points[a] - points[b]) ** 2
        + (points[a + 1] - points[b + 1]) ** 2
        + (points[a + 2] - points[b + 2]) ** 2
      if (squared < distance) {
        nearest = b
        distance = squared
      }
    }
    if (nearest >= 0) edges.push(...points.subarray(a, a + 3), ...points.subarray(nearest, nearest + 3))
  }

  return { points, edges: new Float32Array(edges) }
}

export const ORBIT = new Float32Array(Array.from({ length: 80 }, (_, index) => {
  const angle = index / 80 * Math.PI * 2
  return [Math.cos(angle) * 1.61, Math.sin(angle) * 1.37, 0]
}).flat())

export const SPOKES = new Float32Array(NODE_POSITIONS.flatMap((position) => [
  ...position.map((value) => value * 0.63), ...position,
]))
