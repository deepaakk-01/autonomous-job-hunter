import { Moon, Sun } from 'lucide-react'
import { useTheme } from '../../hooks/useTheme.jsx'
export function ThemeToggle() { const { theme, toggleTheme } = useTheme(); return <button className="icon-button" onClick={toggleTheme} aria-label={`Switch to ${theme === 'dark' ? 'light' : 'dark'} theme`}>{theme === 'dark' ? <Sun size={17} /> : <Moon size={17} />}</button> }
