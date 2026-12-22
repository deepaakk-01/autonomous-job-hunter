import test from 'node:test'
import assert from 'node:assert/strict'
import { evidenceGroups, highlightParts, monthsLabel } from './evidence.js'

test('displays identical excerpts once and retains each source reference', () => {
  const first = { evidence_id: '1', excerpt: 'SAP order management', page_number: 1 }
  const second = { ...first, evidence_id: '2', page_number: 2 }
  assert.deepEqual(evidenceGroups([first, second]), [{ excerpt: first.excerpt, references: [first, second] }])
})

test('highlighting preserves source characters, punctuation and complete terms', () => {
  assert.deepEqual(highlightParts('Used C++ and C#; then c++.', 'C++'), ['Used ', 'C++', ' and C#; then ', 'c++', '.'])
  assert.deepEqual(highlightParts('Pythonic and Python.', 'Python'), ['Pythonic and ', 'Python', '.'])
  assert.equal(monthsLabel(0), '0 months')
})
