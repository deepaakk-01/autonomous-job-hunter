export function evidenceGroups(evidence = []) {
  const groups = new Map()
  for (const item of evidence) {
    const key = item.excerpt || item.evidence_id
    if (!groups.has(key)) groups.set(key, { excerpt: item.excerpt, references: [] })
    groups.get(key).references.push(item)
  }
  return [...groups.values()]
}

export function highlightParts(excerpt, factValue) {
  const term = (typeof factValue === 'string' ? factValue : factValue?.summary)?.trim()
  if (!term || term.length > 180) return [excerpt]
  const literal = term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/\s+/g, '\\s+')
  return excerpt.split(new RegExp(`(?<![\\p{L}\\p{N}_+#])(${literal})(?![\\p{L}\\p{N}_+#])`, 'giu'))
}

export function monthsLabel(months) {
  return `${months} ${months === 1 ? 'month' : 'months'}`
}
