import PropTypes from 'prop-types'
import { useEffect, useMemo, useRef } from 'react'
import { Canvas, useFrame, useThree } from '@react-three/fiber'
import { MathUtils, Vector3 } from 'three'
import { buildNeuralBuffers, NODE_POSITIONS, ORBIT, PARTICLE_COUNT, SPOKES } from './neuralGeometry.js'

const palettes = {
  dark: { points: '#aaa7ff', lines: '#8171ef', core: '#c2cbff', orbit: '#8179ea', nodes: '#a599ff', focus: '#70e6ee' },
  light: { points: '#5753c6', lines: '#7666cf', core: '#5145bc', orbit: '#6558b8', nodes: '#6951cc', focus: '#087f9a' },
}
const camera = { position: [0, 0, 6], fov: 33 }
const renderer = { alpha: true, antialias: false, powerPreference: 'low-power', failIfMajorPerformanceCaveat: true }
const nodeTargets = NODE_POSITIONS.map((position) => new Vector3(...position))

function NeuralCore({ palette, agent, pointer, onReady, onFailure }) {
  const { points, edges } = useMemo(() => buildNeuralBuffers(PARTICLE_COUNT), [])
  const assembly = useRef(null)
  const sphere = useRef(null)
  const orbit = useRef(null)
  const highlight = useRef(null)
  const ready = useRef(false)
  const canvas = useThree((state) => state.gl.domElement)

  useEffect(() => {
    function handleLoss(event) {
      event.preventDefault()
      onFailure(true)
    }
    canvas.addEventListener('webglcontextlost', handleLoss)
    return () => canvas.removeEventListener('webglcontextlost', handleLoss)
  }, [canvas, onFailure])

  useFrame((_, delta) => {
    const dt = Math.min(delta, 0.05)
    assembly.current.rotation.y = MathUtils.damp(assembly.current.rotation.y, pointer.current.x * 0.23, 4, dt)
    assembly.current.rotation.x = MathUtils.damp(assembly.current.rotation.x, pointer.current.y * 0.16, 4, dt)
    sphere.current.rotation.y += dt * 0.13
    orbit.current.rotation.z += dt * 0.055
    highlight.current.position.lerp(nodeTargets[agent], 1 - Math.exp(-9 * dt))
    if (!ready.current) {
      ready.current = true
      onReady(true)
    }
  })

  return (
    <group ref={assembly} rotation={[0, 0, 0.13]}>
      <group ref={sphere} rotation={[0.21, 0, 0]}>
        <points>
          <bufferGeometry><bufferAttribute attach="attributes-position" args={[points, 3]} /></bufferGeometry>
          <pointsMaterial color={palette.points} size={0.026} transparent opacity={0.9} />
        </points>
        <lineSegments>
          <bufferGeometry><bufferAttribute attach="attributes-position" args={[edges, 3]} /></bufferGeometry>
          <lineBasicMaterial color={palette.lines} transparent opacity={0.38} />
        </lineSegments>
      </group>
      <mesh>
        <icosahedronGeometry args={[0.3, 2]} />
        <meshBasicMaterial color={palette.core} />
      </mesh>
      <mesh>
        <icosahedronGeometry args={[0.49, 2]} />
        <meshBasicMaterial color={palette.points} transparent opacity={0.18} depthWrite={false} wireframe />
      </mesh>
      <group ref={orbit}>
        <lineLoop rotation={[0.91, 0.31, -0.27]}>
          <bufferGeometry><bufferAttribute attach="attributes-position" args={[ORBIT, 3]} /></bufferGeometry>
          <lineBasicMaterial color={palette.orbit} transparent opacity={0.58} />
        </lineLoop>
        <lineLoop rotation={[-0.89, 0.24, 0.79]}>
          <bufferGeometry><bufferAttribute attach="attributes-position" args={[ORBIT, 3]} /></bufferGeometry>
          <lineBasicMaterial color={palette.orbit} transparent opacity={0.4} />
        </lineLoop>
      </group>
      <lineSegments>
        <bufferGeometry><bufferAttribute attach="attributes-position" args={[SPOKES, 3]} /></bufferGeometry>
        <lineBasicMaterial color={palette.nodes} transparent opacity={0.52} />
      </lineSegments>
      <points>
        <bufferGeometry>
          <bufferAttribute attach="attributes-position" args={[nodeBuffer, 3]} />
        </bufferGeometry>
        <pointsMaterial color={palette.nodes} size={0.085} />
      </points>
      <mesh ref={highlight} position={nodeTargets[0]}>
        <icosahedronGeometry args={[0.072, 1]} />
        <meshBasicMaterial color={palette.focus} />
      </mesh>
    </group>
  )
}

const nodeBuffer = new Float32Array(NODE_POSITIONS.flat())
const interactionProps = {
  agent: PropTypes.number.isRequired,
  pointer: PropTypes.object.isRequired,
  onReady: PropTypes.func.isRequired,
  onFailure: PropTypes.func.isRequired,
}

NeuralCore.propTypes = { ...interactionProps, palette: PropTypes.object.isRequired }

export default function IntelligenceScene({ active, theme, agent, pointer, onReady, onFailure }) {
  return (
    <Canvas camera={camera} dpr={[1, 1.35]} gl={renderer} flat frameloop={active ? 'always' : 'never'}>
      <NeuralCore
        palette={palettes[theme] ?? palettes.dark}
        agent={agent}
        pointer={pointer}
        onReady={onReady}
        onFailure={onFailure}
      />
    </Canvas>
  )
}

IntelligenceScene.propTypes = {
  ...interactionProps,
  active: PropTypes.bool.isRequired,
  theme: PropTypes.string.isRequired,
}
