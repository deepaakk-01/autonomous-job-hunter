import test from 'node:test'
import assert from 'node:assert/strict'
import {
  canRequestInference,
  confirmedFactMap,
  factDisplayValue,
  inferenceNotice,
  isRoleEligibleFact,
  rankRoles,
  roleQueryKey,
  resolveRoleEvidence,
  roleErrorGuidance,
  roleMetrics,
} from './roleData.js'
import { rolesApi } from '../../services/api.js'

test('roles are sorted by confidence for display without changing the API array', () => {
  const input = [{ confidence: 0.4 }, { confidence: 0.9 }, { confidence: 0.7 }]
  assert.deepEqual(rankRoles(input).map((role) => role.confidence), [0.9, 0.7, 0.4])
  assert.deepEqual(input.map((role) => role.confidence), [0.4, 0.9, 0.7])
})

test('role summary counts search terms and evidence references', () => {
  assert.deepEqual(roleMetrics([
    { suggested_search_terms: ['A', 'B'], evidence: [{}, {}] },
    { suggested_search_terms: ['C'], evidence: [{}] },
  ]), { roles: 2, searchTerms: 3, evidence: 3 })
})

test('only confirmed facts appear in evidence resolution and missing references remain unavailable', () => {
  const fact = { fact_id: 'fact-1', verification_status: 'confirmed', fact_value: { summary: 'Built APIs', details: ['Python'] } }
  const map = confirmedFactMap([fact, { fact_id: 'fact-2', verification_status: 'pending' }])
  const resolved = resolveRoleEvidence({ evidence: [
    { fact_id: 'fact-1', evidence_reason: 'Relevant experience' },
    { fact_id: 'missing-id', evidence_reason: 'No longer available' },
  ] }, map)
  assert.equal(resolved[0].fact, fact)
  assert.equal(resolved[1].fact, null)
  assert.deepEqual(factDisplayValue(fact.fact_value), ['Built APIs', 'Python'])
  assert.equal(isRoleEligibleFact(fact), true)
  assert.equal(isRoleEligibleFact({ verification_status: 'pending', fact_type: 'project' }), false)
  assert.equal(isRoleEligibleFact({ verification_status: 'confirmed', fact_type: 'language' }), false)
})

test('known role admission errors provide safe next steps', () => {
  assert.deepEqual(roleErrorGuidance({ status: 422 }), {
    message: 'There are not enough eligible confirmed facts yet. Review your resume facts first.',
    to: '/onboarding/review',
  })
  assert.equal(roleErrorGuidance({ status: 503, blockers: ['unverifiable_provider_cost'] }).to, '/settings/ai')
  assert.equal(roleErrorGuidance({ status: 401 }).to, '/login')
})

test('role suggestion cache keys are isolated by authenticated user', () => {
  assert.notDeepEqual(roleQueryKey('candidate-account-a'), roleQueryKey('candidate-account-b'))
})

test('inference requires explicit authorization, a ready route, and no pending request', () => {
  assert.equal(canRequestInference({ inFlight: false, authorized: true, blockers: [] }), true)
  assert.equal(canRequestInference({ inFlight: true, authorized: true, blockers: [] }), false)
  assert.equal(canRequestInference({ inFlight: false, authorized: false, blockers: [] }), false)
  assert.equal(canRequestInference({ inFlight: false, authorized: true, blockers: ['recorded_consent_required'] }), false)
})

test('completed and reused inference results have distinct notices and use the approved request body', async () => {
  assert.match(inferenceNotice('completed'), /ready/)
  assert.match(inferenceNotice('reused'), /reused/)
  const calls = []
  await rolesApi.infer(async (path, options) => { calls.push({ path, options }); return { outcome: 'reused', roles: [] } })
  assert.equal(calls[0].path, '/roles/infer')
  assert.equal(calls[0].options.method, 'POST')
  assert.deepEqual(JSON.parse(calls[0].options.body), { external_processing_authorized: true })
})
