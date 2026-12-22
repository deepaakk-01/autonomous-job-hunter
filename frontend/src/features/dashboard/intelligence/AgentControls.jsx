import PropTypes from 'prop-types'

const agents = [
  { name: 'Resume Intelligence', status: 'Available', description: 'Extracts facts from your master resume with evidence for you to review.' },
  { name: 'Role Inference', status: 'Planned', description: 'Suggests role families based on your verified experience.' },
  { name: 'Job Discovery', status: 'Planned', description: 'Finds openings from supported sources.' },
  { name: 'Job Matching', status: 'Planned', description: 'Compares job requirements with your verified experience.' },
  { name: 'Resume Tailoring', status: 'Planned', description: 'Drafts a role-specific resume using verified facts.' },
  { name: 'Human Approval', status: 'Planned', description: 'Keeps application submission behind your explicit approval.' },
]

export function AgentControls({ selected, preview, onSelect, onPreview }) {
  const current = agents[preview ?? selected]

  return (
    <figcaption className="intelligence-controls">
      <p className="intelligence-caption">AI Intelligence Core <span>Illustrative workflow</span></p>
      <div className="intelligence-agents" role="group" aria-label="Explore capabilities">
        {agents.map(({ name }, index) => (
          <button
            key={name}
            type="button"
            aria-pressed={selected === index}
            onClick={() => onSelect(index)}
            onPointerEnter={(event) => {
              if (event.pointerType === 'mouse') onPreview(index)
            }}
            onPointerLeave={() => onPreview(null)}
          >
            {name}
          </button>
        ))}
      </div>
      <p className="intelligence-description" aria-live="polite" aria-atomic="true">
        <strong>{current.name} · {current.status}</strong> {current.description}
      </p>
    </figcaption>
  )
}

AgentControls.propTypes = {
  selected: PropTypes.number.isRequired,
  preview: PropTypes.number,
  onSelect: PropTypes.func.isRequired,
  onPreview: PropTypes.func.isRequired,
}
