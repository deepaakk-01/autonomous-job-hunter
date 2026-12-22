// A track describes where the job is, not how certain its apply status is.
export function jobsForTrack(result, track) {
  if (track !== 'local' && track !== 'remote') return []
  const rows = [...(result[track] ?? []), ...(result[`unverified_${track}`] ?? [])]
  const used = new Set()
  return rows.filter((job) => {
    if (used.has(job.key) || !['verified_open', 'unverified'].includes(job.status)) return false
    used.add(job.key)
    return true
  })
}
