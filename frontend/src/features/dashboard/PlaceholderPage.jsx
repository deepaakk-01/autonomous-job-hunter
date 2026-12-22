import PropTypes from 'prop-types'
import { ArrowRight, Construction } from 'lucide-react'
import { Link } from 'react-router-dom'
export function PlaceholderPage({ title, label }) { return <section className="placeholder-card"><span className="eyebrow"><Construction size={14}/> {label}</span><h1>{title}</h1><p>This area is a foundation for the next implementation phase. It does not display simulated job results or claim an unfinished feature is available.</p><Link className="quiet-link" to="/">Return to overview <ArrowRight size={15}/></Link></section> }
PlaceholderPage.propTypes = { title: PropTypes.string.isRequired, label: PropTypes.string.isRequired }
