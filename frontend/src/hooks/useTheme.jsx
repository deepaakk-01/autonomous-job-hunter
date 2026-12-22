import PropTypes from 'prop-types'
import { createContext, useContext, useEffect, useMemo, useState } from 'react'
const ThemeContext = createContext(null)
export function ThemeProvider({ children }) {
  const [theme, setTheme] = useState(() => localStorage.getItem('ajh-theme') || 'dark')
  useEffect(() => { document.documentElement.dataset.theme = theme; localStorage.setItem('ajh-theme', theme) }, [theme])
  const value = useMemo(() => ({ theme, toggleTheme: () => setTheme((v) => v === 'dark' ? 'light' : 'dark') }), [theme])
  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>
}
ThemeProvider.propTypes = { children: PropTypes.node.isRequired }
export const useTheme = () => useContext(ThemeContext)
