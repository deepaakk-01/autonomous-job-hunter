import PropTypes from 'prop-types'
import { Component, Suspense, lazy, useEffect, useRef, useState } from 'react'
import { motion } from 'motion/react'
import { useTheme } from '../../hooks/useTheme.jsx'
import { AgentControls } from './intelligence/AgentControls.jsx'
import { useCoreVisibility } from './intelligence/useCoreVisibility.js'
import './intelligence/intelligence.css'

const IntelligenceScene = lazy(() => import('./intelligence/IntelligenceScene.jsx'))

class SceneBoundary extends Component {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  render() {
    return this.state.failed ? null : this.props.children
  }
}

SceneBoundary.propTypes = { children: PropTypes.node.isRequired }

export function HeroVisual() {
  const { theme } = useTheme()
  const visual = useRef(null)
  const pointer = useRef({ x: 0, y: 0 })
  const { eligible, visible, active } = useCoreVisibility(visual)
  const [started, setStarted] = useState(false)
  const [ready, setReady] = useState(false)
  const [failed, setFailed] = useState(false)
  const [selected, setSelected] = useState(0)
  const [preview, setPreview] = useState(null)

  useEffect(() => {
    if (eligible && visible && active) setStarted(true)
    if (!eligible) setReady(false)
  }, [eligible, visible, active])

  function movePointer(event) {
    if (event.pointerType !== 'mouse' && event.pointerType !== 'pen') return
    const bounds = event.currentTarget.getBoundingClientRect()
    pointer.current.x = 2 * (event.clientX - bounds.left) / bounds.width - 1
    pointer.current.y = 2 * (event.clientY - bounds.top) / bounds.height - 1
  }

  function resetPointer() {
    pointer.current.x = 0
    pointer.current.y = 0
  }

  return (
    <figure className="hero-visual intelligence-hero" ref={visual} aria-label="AI Intelligence Core">
      <div className="intelligence-stage" onPointerMove={movePointer} onPointerLeave={resetPointer}>
        <div className="intelligence-static" data-visible={!eligible || !ready || failed} aria-hidden="true">
          <i /><i /><i />
        </div>
        {eligible && started && !failed && (
          <SceneBoundary>
            <Suspense fallback={null}>
              <motion.div
                className="intelligence-canvas"
                initial={false}
                animate={{ opacity: ready ? 1 : 0 }}
                transition={{ duration: 0.45 }}
                aria-hidden="true"
              >
                <IntelligenceScene
                  active={active}
                  theme={theme}
                  agent={preview ?? selected}
                  pointer={pointer}
                  onReady={setReady}
                  onFailure={setFailed}
                />
              </motion.div>
            </Suspense>
          </SceneBoundary>
        )}
      </div>
      <AgentControls selected={selected} preview={preview} onSelect={setSelected} onPreview={setPreview} />
    </figure>
  )
}
