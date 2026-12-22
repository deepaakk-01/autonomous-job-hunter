import { useEffect, useState } from 'react'
import PropTypes from 'prop-types'
import { useAuth } from '../auth/AuthProvider.jsx'

function ReviewDraft({ draft, searchId }) {
  const { request } = useAuth()
  const [answers, setAnswers] = useState(draft.answers.map((item) => item.value))
  const [reviewed, setReviewed] = useState(false)
  const [downloading, setDownloading] = useState(false)
  const [error, setError] = useState('')
  const [exportedPdf, setExportedPdf] = useState(null)
  useEffect(() => {
    if (!exportedPdf) return undefined
    return () => URL.revokeObjectURL(exportedPdf.url)
  }, [exportedPdf])
  function update(index, value) {
    setExportedPdf(null)
    setAnswers((current) => current.map((answer, i) => i === index ? value : answer))
    setReviewed(false)
  }
  async function download() {
    if (!reviewed || downloading) return
    if (!draft.preview_hash || !searchId) {
      setError('Choose Prepare drafts again to enable PDF download.')
      return
    }
    setDownloading(true)
    setError('')
    try {
      const pdf = await request('/job-hunt/draft-preview-pdf', { method: 'POST', responseType: 'blob',
        body: JSON.stringify({ search_id: searchId, key: draft.key, preview_hash: draft.preview_hash, answers }) })
      if (pdf.type !== 'application/pdf' || !pdf.size) throw new Error('Invalid review PDF')
      const url = URL.createObjectURL(pdf)
      const filename = (draft.title + '-' + draft.employer).replace(/[^a-z0-9-]+/gi, '-').slice(0, 90) + '-draft-review.pdf'
      setExportedPdf({ url, filename })
      const link = document.createElement('a')
      link.href = url
      link.download = filename
      document.body.appendChild(link)
      try { link.click() } finally { link.remove() }
    } catch (failure) {
      setError(failure.status === 409 ? 'This preview changed. Prepare drafts again, then review the current version.'
        : 'The review PDF could not be downloaded. Nothing was submitted.')
    } finally { setDownloading(false) }
  }
  return <article className="discovery-card">
    <h3>{draft.title} — {draft.employer}</h3>
    <p className="muted">{draft.needs_manual_check ? 'Needs manual check before applying.' : 'Verified open when this draft was prepared. Recheck before applying.'}</p>
    <details><summary>Preview tailored resume</summary><pre className="hunt-preview">{draft.resume_text}</pre></details>
    <details><summary>Preview cover letter</summary><pre className="hunt-preview">{draft.cover_letter_text}</pre></details>
    <details><summary>Review answer worksheet</summary>
      <p>These are optional notes, not the employer form. Fill in only what the actual application asks.</p>
      <div className="hunt-fields">{draft.answers.map((field, index) => <label key={field.label}>{field.label}
        <textarea rows={2} maxLength={1600} value={answers[index]} placeholder="Needs your answer"
          onChange={(event) => update(index, event.target.value)} />
      </label>)}</div>
    </details>
    <div className="hunt-actions">
      <label className="check-line"><input type="checkbox" checked={reviewed}
        onChange={(event) => setReviewed(event.target.checked)} /> I reviewed this draft</label>
      <button type="button" className="button" disabled={!reviewed || downloading} onClick={download}>
        {downloading ? 'Preparing PDF…' : 'Download review PDF'}</button>
    </div>
    {exportedPdf && reviewed && <p role="status">
      Review PDF is ready. If it did not save,{' '}
      <a href={exportedPdf.url} download={exportedPdf.filename}>save the PDF</a>{' or '}
      <a href={exportedPdf.url} target="_blank" rel="noopener noreferrer">open the PDF</a>.
    </p>}
    {error && <p role="alert">{error}</p>}
  </article>
}
ReviewDraft.propTypes = { draft: PropTypes.object.isRequired, searchId: PropTypes.string }

export function BulkDraftReview({ batch, version, searchId, onClear }) {
  return <section className="workspace-card" aria-label="Bulk draft review">
    <h2>Bulk draft review</h2>
    <p>Local preview only. Nothing was submitted or added to Applications. Download your review copies before leaving this page.</p>
    {batch.drafts.map((draft) => <ReviewDraft key={version + ':' + draft.key} draft={draft} searchId={searchId} />)}
    {batch.skipped.length > 0 && <ul>{batch.skipped.map((item) =>
      <li key={item.key}>{item.title ? item.title + ': ' : ''}{item.reason}</li>)}</ul>}
    <button className="text-action" type="button" onClick={onClear}>Clear draft previews</button>
  </section>
}
BulkDraftReview.propTypes = { batch: PropTypes.object.isRequired, version: PropTypes.number.isRequired, searchId: PropTypes.string, onClear: PropTypes.func.isRequired }
