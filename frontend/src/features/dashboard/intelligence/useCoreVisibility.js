import { useEffect, useState } from 'react'

export function useCoreVisibility(target) {
  const [eligible, setEligible] = useState(false)
  const [visible, setVisible] = useState(false)
  const [tabVisible, setTabVisible] = useState(false)

  useEffect(() => {
    const query = window.matchMedia('(min-width: 768px) and (prefers-reduced-motion: no-preference)')
    function updateEligibility() {
      const memory = navigator.deviceMemory
      setEligible(query.matches && !(memory > 0 && memory <= 2))
    }
    function updateTab() {
      setTabVisible(document.visibilityState === 'visible')
    }

    const observer = typeof IntersectionObserver === 'function'
      ? new IntersectionObserver(([entry]) => setVisible(entry.isIntersecting))
      : null
    if (observer) observer.observe(target.current)
    else setVisible(true)
    updateEligibility()
    updateTab()
    query.addEventListener('change', updateEligibility)
    document.addEventListener('visibilitychange', updateTab)
    return () => {
      observer?.disconnect()
      query.removeEventListener('change', updateEligibility)
      document.removeEventListener('visibilitychange', updateTab)
    }
  }, [target])

  return { eligible, visible, active: visible && tabVisible }
}
