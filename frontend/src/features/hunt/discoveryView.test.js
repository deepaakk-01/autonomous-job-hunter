import assert from 'node:assert/strict'
import test from 'node:test'
import { jobsForTrack } from './discoveryView.js'

test('local and remote show both verified openings and recent leads without mixing tracks', () => {
  const verified = { key: 'confirmed', status: 'verified_open', publication_date: null }
  const local = { key: 'local-board', status: 'unverified', publication_date: '2026-12-17' }
  const remote = { key: 'remote-board', status: 'unverified', publication_date: '2026-12-16' }
  const result = { local: [verified], remote: [], unverified_local: [local], unverified_remote: [remote] }
  assert.deepEqual(jobsForTrack(result, 'local'), [verified, local])
  assert.deepEqual(jobsForTrack(result, 'remote'), [remote])
  assert.equal(local.status, 'unverified')
})

test('closed and expired rows cannot enter the main job views; verified evidence wins duplicates', () => {
  const live = { key: '1', status: 'verified_open' }
  const result = { local: [live], unverified_local: [
    { key: '1', status: 'unverified' }, { key: '2', status: 'closed' }, { key: '3', status: 'expired' },
  ] }
  assert.deepEqual(jobsForTrack(result, 'local'), [live])
})
