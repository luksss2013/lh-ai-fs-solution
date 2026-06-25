import { useState } from 'react'

// Visual language for verdicts. The point of the UI is to let a lawyer triage
// in seconds, so verdict and confidence are the loudest signals, and the
// honest "unverifiable" outcome is visually distinct from a confirmed problem —
// it reads as a neutral note, not a red flag.
const VERDICT_STYLE = {
  contradicted:       { label: 'Contradicted',        color: '#b91c1c', bg: '#fef2f2', border: '#fecaca' },
  misrepresented:     { label: 'Misrepresented',      color: '#c2410c', bg: '#fff7ed', border: '#fed7aa' },
  fabrication_likely: { label: 'Fabrication likely',  color: '#a21caf', bg: '#fdf4ff', border: '#f5d0fe' },
  unverifiable:       { label: 'Could not verify',    color: '#475569', bg: '#f8fafc', border: '#e2e8f0' },
  supported:          { label: 'Supported',           color: '#15803d', bg: '#f0fdf4', border: '#bbf7d0' },
}

const SEVERITY_RANK = { high: 0, medium: 1, low: 2, info: 3 }
const PROBLEM_VERDICTS = new Set(['contradicted', 'misrepresented', 'fabrication_likely'])

function ConfidenceBar({ value }) {
  if (value == null) return <span style={{ color: '#94a3b8' }}>—</span>
  const pct = Math.round(value * 100)
  // Hue from amber (low) to green (high) so calibration is readable at a glance.
  const hue = Math.round(value * 120)
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 120 }}>
      <div style={{ flex: 1, height: 6, background: '#e2e8f0', borderRadius: 3 }}>
        <div style={{ width: `${pct}%`, height: '100%', background: `hsl(${hue} 70% 45%)`, borderRadius: 3 }} />
      </div>
      <span style={{ fontSize: 12, color: '#475569', fontVariantNumeric: 'tabular-nums' }}>{pct}%</span>
    </div>
  )
}

function FindingCard({ finding }) {
  const style = VERDICT_STYLE[finding.verdict] || VERDICT_STYLE.unverifiable
  return (
    <div style={{ border: `1px solid ${style.border}`, background: style.bg, borderRadius: 8, padding: 16, marginBottom: 12 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 12 }}>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <span style={{ background: style.color, color: 'white', fontSize: 11, fontWeight: 600, padding: '3px 8px', borderRadius: 4, textTransform: 'uppercase', letterSpacing: 0.4 }}>
            {style.label}
          </span>
          <span style={{ fontSize: 12, color: '#64748b', textTransform: 'capitalize' }}>
            {finding.claim_type} · {finding.severity} severity
          </span>
        </div>
        <div style={{ width: 130 }}><ConfidenceBar value={finding.confidence} /></div>
      </div>

      <p style={{ margin: '10px 0 6px', fontWeight: 600, color: '#0f172a' }}>{finding.summary}</p>
      <p style={{ margin: '0 0 10px', fontSize: 14, color: '#334155', lineHeight: 1.5 }}>{finding.reasoning}</p>

      {finding.evidence_span && (
        <blockquote style={{ margin: '0 0 8px', padding: '8px 12px', background: 'rgba(255,255,255,0.7)', borderLeft: `3px solid ${style.color}`, fontSize: 13, color: '#1e293b', fontStyle: 'italic' }}>
          “{finding.evidence_span}”
          {finding.evidence_source_document && (
            <span style={{ display: 'block', marginTop: 4, fontStyle: 'normal', fontSize: 11, color: '#64748b' }}>
              — {finding.evidence_source_document}
            </span>
          )}
        </blockquote>
      )}

      {finding.confidence_reasoning && (
        <p style={{ margin: 0, fontSize: 12, color: '#64748b' }}>
          <strong>Confidence:</strong> {finding.confidence_reasoning}
        </p>
      )}
    </div>
  )
}

function AgentTrace({ trace, errors }) {
  if (!trace?.length && !errors?.length) return null
  const anyFailed = trace?.some((t) => !t.ok)
  return (
    <details style={{ marginTop: 24, fontSize: 13 }} open={anyFailed}>
      <summary style={{ cursor: 'pointer', color: '#475569', fontWeight: 600 }}>
        Pipeline trace {anyFailed ? '— ⚠ ran in degraded mode' : '— all agents ok'}
      </summary>
      <div style={{ marginTop: 8 }}>
        {trace?.map((t, i) => (
          <div key={i} style={{ display: 'flex', gap: 8, padding: '2px 0', color: t.ok ? '#15803d' : '#b91c1c' }}>
            <span>{t.ok ? '✓' : '✕'}</span><span>{t.agent}</span>
            {t.detail && <span style={{ color: '#94a3b8' }}>— {t.detail}</span>}
          </div>
        ))}
        {errors?.map((e, i) => (
          <div key={`e-${i}`} style={{ color: '#b91c1c', marginTop: 4 }}>⚠ {e}</div>
        ))}
      </div>
    </details>
  )
}

function Report({ report }) {
  const findings = [...(report.findings || [])].sort((a, b) => {
    const sev = (SEVERITY_RANK[a.severity] ?? 9) - (SEVERITY_RANK[b.severity] ?? 9)
    if (sev !== 0) return sev
    return (b.confidence ?? 0) - (a.confidence ?? 0)
  })
  const problems = findings.filter((f) => PROBLEM_VERDICTS.has(f.verdict))
  const abstained = findings.filter((f) => f.verdict === 'unverifiable')
  const clean = findings.filter((f) => f.verdict === 'supported')

  return (
    <div style={{ marginTop: 24 }}>
      {/* Headline counters */}
      <div style={{ display: 'flex', gap: 12, marginBottom: 20, flexWrap: 'wrap' }}>
        <Stat label="Claims examined" value={report.claims_examined} />
        <Stat label="Flags raised" value={report.flags_raised} accent="#b91c1c" />
        <Stat label="Could not verify" value={abstained.length} accent="#475569" />
      </div>

      {report.judicial_memo && (
        <div style={{ background: '#0f172a', color: '#f1f5f9', padding: 20, borderRadius: 8, marginBottom: 24 }}>
          <h2 style={{ margin: '0 0 8px', fontSize: 15, textTransform: 'uppercase', letterSpacing: 1, color: '#94a3b8' }}>
            Judicial Memo
          </h2>
          <p style={{ margin: 0, lineHeight: 1.6, fontSize: 15 }}>{report.judicial_memo}</p>
        </div>
      )}

      <Section title={`Problems flagged (${problems.length})`} findings={problems}
               empty="No confirmed or suspected problems were flagged." />
      <Section title={`Could not verify (${abstained.length})`} findings={abstained}
               empty={null}
               note="Honest abstentions — the pipeline lacked the evidence (e.g. a legal database) to reach a verdict. These are not accusations." />
      {clean.length > 0 && (
        <Section title={`Checked and consistent (${clean.length})`} findings={clean} empty={null} />
      )}

      <AgentTrace trace={report.agent_trace} errors={report.errors} />
    </div>
  )
}

function Stat({ label, value, accent = '#0f172a' }) {
  return (
    <div style={{ border: '1px solid #e2e8f0', borderRadius: 8, padding: '12px 18px', minWidth: 120 }}>
      <div style={{ fontSize: 28, fontWeight: 700, color: accent, fontVariantNumeric: 'tabular-nums' }}>{value ?? 0}</div>
      <div style={{ fontSize: 12, color: '#64748b' }}>{label}</div>
    </div>
  )
}

function Section({ title, findings, empty, note }) {
  if (!findings.length && empty === null) return null
  return (
    <div style={{ marginBottom: 24 }}>
      <h3 style={{ fontSize: 14, textTransform: 'uppercase', letterSpacing: 0.6, color: '#475569', borderBottom: '1px solid #e2e8f0', paddingBottom: 6 }}>
        {title}
      </h3>
      {note && <p style={{ fontSize: 13, color: '#64748b', margin: '8px 0 12px' }}>{note}</p>}
      {findings.length ? findings.map((f) => <FindingCard key={f.claim_id} finding={f} />)
                       : <p style={{ color: '#94a3b8', fontSize: 14 }}>{empty}</p>}
    </div>
  )
}

function App() {
  const [report, setReport] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)

  const runAnalysis = async () => {
    setLoading(true); setError(null); setReport(null)
    try {
      const response = await fetch('http://localhost:8002/analyze', { method: 'POST' })
      if (!response.ok) throw new Error(`Server responded with ${response.status}`)
      setReport(await response.json())
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }

  return (
    <div style={{ maxWidth: 860, margin: '40px auto', padding: '0 20px', fontFamily: 'system-ui, -apple-system, sans-serif', color: '#0f172a' }}>
      <h1 style={{ marginBottom: 4 }}>BS Detector</h1>
      <p style={{ color: '#64748b', marginTop: 0 }}>
        Multi-agent verification for the <em>Rivera v. Harmon Construction Group</em> motion.
      </p>

      <button
        onClick={runAnalysis}
        disabled={loading}
        style={{
          padding: '10px 24px', fontSize: 16, fontWeight: 600, color: 'white',
          background: loading ? '#94a3b8' : '#0f172a', border: 'none', borderRadius: 6,
          cursor: loading ? 'not-allowed' : 'pointer',
        }}
      >
        {loading ? 'Analyzing…' : 'Run Analysis'}
      </button>

      {loading && (
        <p style={{ marginTop: 16, color: '#64748b' }}>
          Running the pipeline against the live model — this takes a few seconds.
        </p>
      )}

      {error && (
        <div style={{ marginTop: 20, padding: 16, background: '#fef2f2', border: '1px solid #fecaca', borderRadius: 8, color: '#b91c1c' }}>
          <strong>Error:</strong> {error}
          <p style={{ margin: '6px 0 0', fontSize: 13, color: '#7f1d1d' }}>
            Is the backend running, and is OPENAI_API_KEY set in backend/.env?
          </p>
        </div>
      )}

      {report && <Report report={report} />}

      {!report && !loading && !error && (
        <p style={{ marginTop: 20, color: '#94a3b8' }}>
          Click “Run Analysis” to verify the motion against the case file.
        </p>
      )}
    </div>
  )
}

export default App
