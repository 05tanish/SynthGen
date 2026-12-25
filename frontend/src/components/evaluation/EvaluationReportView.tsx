import React, { useState } from 'react';
import {
  BarChart,
  Bar,
  XAxis,
  YAxis,
  Tooltip,
  Legend,
  ResponsiveContainer,
  CartesianGrid,
} from 'recharts';
import { Card, CardContent } from '../ui/Card';
import {
  buildCorrelationChartData,
  buildMlComparisonChartData,
  buildSimplifiedReport,
  componentStatusColor,
  evaluationModeLabel,
  evidenceCategoryLabel,
  evaluationSummary,
  metricText,
  shortHash,
  simpleStatusColor,
} from '../../lib/evaluationPresentation.mjs';

type JsonRecord = Record<string, any>;

interface EvaluationReportViewProps {
  report: JsonRecord;
}

const StatusPill: React.FC<{ label: string }> = ({ label }) => {
  const color = simpleStatusColor(label);
  const bg =
    label === 'Passed' || label === 'Approved'
      ? 'rgba(16, 185, 129, 0.12)'
      : label === 'Failed' || label === 'Not approved'
        ? 'rgba(239, 68, 68, 0.12)'
        : label === 'Warning' || label === 'Pending / Undetermined'
          ? 'rgba(245, 158, 11, 0.12)'
          : 'rgba(148, 163, 184, 0.12)';
  return (
    <span
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        padding: '0.2rem 0.55rem',
        borderRadius: '999px',
        fontSize: '0.72rem',
        fontWeight: 600,
        color,
        backgroundColor: bg,
        whiteSpace: 'nowrap',
      }}
    >
      {label}
    </span>
  );
};

const SectionHeading: React.FC<{ title: string; status?: string; subtitle?: string }> = ({ title, status, subtitle }) => (
  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', flexWrap: 'wrap', gap: '0.5rem', marginBottom: '0.75rem' }}>
    <div>
      <h4 style={{ margin: 0, fontSize: '0.95rem', fontWeight: 600, color: 'var(--text-primary)' }}>{title}</h4>
      {subtitle && <p style={{ margin: '0.15rem 0 0', fontSize: '0.75rem', color: 'var(--text-secondary)' }}>{subtitle}</p>}
    </div>
    {status && (
      <span style={{ fontSize: '0.72rem', fontWeight: 600, color: componentStatusColor(status), textTransform: 'uppercase' }}>
        {status}
      </span>
    )}
  </div>
);

const MetricRow: React.FC<{
  name: string;
  value: string;
  measures: string;
  direction: string;
  interpretation: string;
}> = ({ name, value, measures, direction, interpretation }) => (
  <tr style={{ borderBottom: '1px solid var(--border-subtle)' }}>
    <td style={{ padding: '0.5rem', fontWeight: 500, color: 'var(--text-primary)' }}>{name}</td>
    <td style={{ padding: '0.5rem', fontFamily: 'monospace', color: 'var(--text-primary)' }}>{value}</td>
    <td style={{ padding: '0.5rem', color: 'var(--text-secondary)' }}>{measures}</td>
    <td style={{ padding: '0.5rem', color: 'var(--text-secondary)' }}>{direction}</td>
    <td style={{ padding: '0.5rem', color: 'var(--text-secondary)' }}>{interpretation}</td>
  </tr>
);

export default function EvaluationReportView({ report }: EvaluationReportViewProps) {
  const [showDetails, setShowDetails] = useState(false);
  const summary = evaluationSummary(report);
  const simple = buildSimplifiedReport(report);
  const status = report.evaluation_status;
  const acceptanceStatus = report.acceptance_status;
  const acceptanceDecision = report.acceptance_decision || {};
  const provenance = report.provenance || {};
  const execMeta = report.execution_metadata || {};
  const generator = execMeta.generator || {};
  const schema = report.schema_details || {};
  const dataQuality = report.data_quality_details || {};
  const statistical = report.statistical_details || {};
  const privacy = report.privacy_details || {};
  const ml = report.ml_utility_details || {};
  const benchmarkEval = report.benchmark_evaluation_details || {};
  const benchProv = benchmarkEval.benchmark_provenance || {};
  const benchDiffEntries = Object.entries(benchmarkEval.metric_differences || {}) as Array<[string, JsonRecord]>;
  const benchChartData = buildMlComparisonChartData(benchmarkEval);
  const robustness = report.robustness_details || {};
  const history: JsonRecord[] = Array.isArray(report.iteration_history) ? report.iteration_history : [];
  const warnings: string[] = Array.isArray(report.warnings) ? report.warnings : [];
  const limitations: string[] = Array.isArray(report.limitations) ? report.limitations : [];
  const intel = report.dataset_intelligence || {};
  const qual = intel.qualification || {};
  const prep = report.preparation_manifest || {};
  const promptConflicts: string[] = Array.isArray(report.prompt_schema_conflicts) ? report.prompt_schema_conflicts : [];
  const splitMeta = execMeta.split_metadata || {};
  const isPromptSeed = simple.isPromptSeed;
  const strictSplitFailed = Boolean(report.strict_split_failed);
  const mlDiffEntries = Object.entries(ml.metric_differences || {}) as Array<[string, JsonRecord]>;

  const corrData = buildCorrelationChartData(statistical);
  const mlData = buildMlComparisonChartData(ml);
  const nnHistogram: JsonRecord[] = privacy.metrics?.nearest_neighbor_distance?.histogram || [];

  const statColumns = Object.entries(statistical.columns || {}) as Array<[string, JsonRecord]>;
  const sampleCategoryColumn = statColumns.find(
    ([, col]) => col?.type === 'categorical' && Array.isArray(col.category_distribution) && col.category_distribution.length > 0
  );
  const categoryChartData = sampleCategoryColumn
    ? sampleCategoryColumn[1].category_distribution.slice(0, 10).map((entry: JsonRecord) => ({
        category: String(entry.display_value).slice(0, 16),
        reference: entry.real_probability != null ? Number((entry.real_probability * 100).toFixed(2)) : 0,
        synthetic: entry.synthetic_probability != null ? Number((entry.synthetic_probability * 100).toFixed(2)) : 0,
      }))
    : [];

  if (!summary.available) {
    const failed = status === 'FAILED';
    const incomplete = status === 'INCOMPLETE';
    return (
      <Card>
        <CardContent style={{ padding: '1.25rem' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
            <strong>{failed ? 'Evaluation failed' : incomplete ? 'Evaluation incomplete' : 'Evaluation unavailable'}</strong>
            <StatusPill label={failed ? 'Failed' : 'Not evaluated'} />
          </div>
          <p style={{ margin: '0.5rem 0 0', fontSize: '0.84rem', color: 'var(--text-secondary)' }}>
            {failed
              ? 'The generated dataset is available, but quality checks could not be completed.'
              : incomplete
                ? 'There are not enough completed evaluation results to summarize this run.'
                : 'No evaluation results are available for this generation.'}
          </p>
          {report.error_message && <p style={{ margin: '0.5rem 0 0', fontSize: '0.82rem', color: 'var(--error-color)' }}>{report.error_message}</p>}
        </CardContent>
      </Card>
    );
  }

  const releaseBg =
    simple.release.label === 'Approved'
      ? 'rgba(16, 185, 129, 0.08)'
      : simple.release.label === 'Not approved'
        ? 'rgba(239, 68, 68, 0.08)'
        : 'rgba(245, 158, 11, 0.08)';
  const releaseBorder =
    simple.release.label === 'Approved'
      ? 'rgba(16, 185, 129, 0.25)'
      : simple.release.label === 'Not approved'
        ? 'rgba(239, 68, 68, 0.25)'
        : 'rgba(245, 158, 11, 0.25)';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.9rem' }}>
      {/* A. Dataset Overview */}
      <Card>
        <CardContent style={{ padding: '1.15rem 1.25rem' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.5rem', marginBottom: '0.85rem' }}>
            <h3 style={{ margin: 0, fontSize: '1rem', fontWeight: 600, color: 'var(--text-primary)' }}>Evaluation Report</h3>
            <StatusPill label={simple.overview.evaluationStatusLabel === 'Completed' ? 'Passed' : simple.overview.evaluationStatusLabel === 'Failed' ? 'Failed' : 'Not evaluated'} />
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(145px, 1fr))', gap: '0.75rem' }}>
            <div style={{ padding: '0.7rem 0.85rem', backgroundColor: 'var(--bg-secondary)', borderRadius: 'var(--radius-sm)' }}>
              <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)' }}>Synthetic rows</div>
              <div style={{ fontSize: '1.05rem', fontWeight: 600, color: 'var(--text-primary)', marginTop: '0.15rem' }}>
                {simple.overview.syntheticRows != null ? simple.overview.syntheticRows.toLocaleString() : '—'}
              </div>
            </div>
            <div style={{ padding: '0.7rem 0.85rem', backgroundColor: 'var(--bg-secondary)', borderRadius: 'var(--radius-sm)' }}>
              <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)' }}>Columns</div>
              <div style={{ fontSize: '1.05rem', fontWeight: 600, color: 'var(--text-primary)', marginTop: '0.15rem' }}>
                {simple.overview.columns != null ? simple.overview.columns.toLocaleString() : '—'}
              </div>
            </div>
            {simple.overview.generator && (
              <div style={{ padding: '0.7rem 0.85rem', backgroundColor: 'var(--bg-secondary)', borderRadius: 'var(--radius-sm)' }}>
                <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)' }}>Generator</div>
                <div style={{ fontSize: '0.95rem', fontWeight: 600, color: 'var(--text-primary)', marginTop: '0.2rem' }}>
                  {simple.overview.generator}
                </div>
              </div>
            )}
            <div style={{ padding: '0.7rem 0.85rem', backgroundColor: 'var(--bg-secondary)', borderRadius: 'var(--radius-sm)' }}>
              <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)' }}>Evaluation status</div>
              <div style={{ fontSize: '0.95rem', fontWeight: 600, color: 'var(--text-primary)', marginTop: '0.2rem' }}>
                {simple.overview.evaluationStatusLabel}
              </div>
            </div>
          </div>

          {summary.legacy && (
            <p style={{ margin: '0.75rem 0 0', color: 'var(--text-secondary)', fontSize: '0.78rem' }}>
              Legacy report: detailed check results were not recorded by the previous evaluator.
            </p>
          )}
          {report.error_message && (
            <p style={{ margin: '0.6rem 0 0', fontSize: '0.82rem', color: 'var(--error-color)' }}>{report.error_message}</p>
          )}
        </CardContent>
      </Card>

      {/* D. Release Status */}
      <div
        style={{
          padding: '0.9rem 1.15rem',
          borderRadius: 'var(--radius-sm)',
          backgroundColor: releaseBg,
          border: `1px solid ${releaseBorder}`,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: '0.65rem',
        }}
      >
        <div>
          <div style={{ fontSize: '0.72rem', fontWeight: 600, color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.03em' }}>
            Release status
          </div>
          <div style={{ fontSize: '0.86rem', color: 'var(--text-primary)', marginTop: '0.15rem' }}>
            {simple.release.sentence}
          </div>
        </div>
        <StatusPill label={simple.release.label} />
      </div>

      {/* B. Evaluation Summary */}
      {!summary.legacy ? (
        <Card>
          <CardContent style={{ padding: '1.15rem 1.25rem' }}>
            <h4 style={{ margin: '0 0 0.65rem', fontSize: '0.92rem', fontWeight: 600, color: 'var(--text-primary)' }}>
              Evaluation Summary
            </h4>
            <div style={{ display: 'flex', flexDirection: 'column' }}>
              {simple.summaryRows.map((row, idx) => (
                <div
                  key={row.key}
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    padding: '0.55rem 0',
                    borderBottom: idx < simple.summaryRows.length - 1 ? '1px solid var(--border-subtle)' : 'none',
                  }}
                >
                  <span style={{ fontSize: '0.86rem', color: 'var(--text-primary)' }}>{row.label}</span>
                  <StatusPill label={row.status} />
                </div>
              ))}
            </div>
          </CardContent>
        </Card>
      ) : (
        <Card>
          <CardContent style={{ padding: '1.15rem 1.25rem' }}>
            <h4 style={{ margin: '0 0 0.65rem', fontSize: '0.92rem', fontWeight: 600, color: 'var(--text-primary)' }}>
              Saved Scores
            </h4>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '0.65rem' }}>
              {summary.items.map((item) => (
                <div key={item.label} style={{ padding: '0.65rem', border: '1px solid var(--border-subtle)', borderRadius: 'var(--radius-sm)' }}>
                  <div style={{ color: 'var(--text-muted)', fontSize: '0.72rem' }}>{item.label}</div>
                  <div style={{ color: 'var(--text-primary)', fontWeight: 600, marginTop: '0.15rem' }}>{item.value}</div>
                </div>
              ))}
            </div>
          </CardContent>
        </Card>
      )}

      {/* ML Utility & Privacy (concise side-by-side summary cards) */}
      {!summary.legacy && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: '0.9rem' }}>
          <Card>
            <CardContent style={{ padding: '1.1rem 1.2rem' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem', marginBottom: '0.55rem' }}>
                <h4 style={{ margin: 0, fontSize: '0.9rem', fontWeight: 600, color: 'var(--text-primary)' }}>
                  {simple.mlUtility.isPromptSeed ? 'ML Utility (Seed-based)' : 'ML Utility'}
                </h4>
                <StatusPill label={simple.mlUtility.status} />
              </div>

              {simple.mlUtility.hasMetrics ? (
                <>
                  <div style={{ display: 'flex', gap: '1.25rem', flexWrap: 'wrap', marginBottom: '0.45rem' }}>
                    <div>
                      <div style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>TRTR ({simple.mlUtility.metricName})</div>
                      <div style={{ fontSize: '0.98rem', fontWeight: 600, color: 'var(--text-primary)' }}>{metricText(simple.mlUtility.trtr)}</div>
                    </div>
                    <div>
                      <div style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>TSTR ({simple.mlUtility.metricName})</div>
                      <div style={{ fontSize: '0.98rem', fontWeight: 600, color: 'var(--text-primary)' }}>{metricText(simple.mlUtility.tstr)}</div>
                    </div>
                  </div>
                  <p style={{ margin: 0, fontSize: '0.8rem', color: 'var(--text-secondary)' }}>{simple.mlUtility.summary}</p>
                </>
              ) : (
                <p style={{ margin: 0, fontSize: '0.82rem', color: 'var(--text-secondary)' }}>{simple.mlUtility.summary}</p>
              )}

              <p style={{ margin: '0.55rem 0 0', fontSize: '0.73rem', color: 'var(--text-muted)' }}>
                {simple.mlUtility.note}
              </p>
            </CardContent>
          </Card>

          <Card>
            <CardContent style={{ padding: '1.1rem 1.2rem' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem', marginBottom: '0.55rem' }}>
                <h4 style={{ margin: 0, fontSize: '0.9rem', fontWeight: 600, color: 'var(--text-primary)' }}>
                  Privacy Checks
                </h4>
                <StatusPill label={simple.privacy.status} />
              </div>
              <p style={{ margin: 0, fontSize: '0.82rem', color: 'var(--text-secondary)' }}>{simple.privacy.summary}</p>
              <p style={{ margin: '0.55rem 0 0', fontSize: '0.73rem', color: 'var(--text-muted)' }}>
                {simple.privacy.limitation}
              </p>
            </CardContent>
          </Card>
        </div>
      )}

      {/* Optional concise Independent Benchmark card */}
      {!summary.legacy && simple.benchmark && (
        <Card>
          <CardContent style={{ padding: '1rem 1.2rem' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
              <div style={{ fontSize: '0.88rem', fontWeight: 600, color: 'var(--text-primary)' }}>
                Independent Benchmark: {simple.benchmark.name}
              </div>
              <StatusPill label={simple.benchmark.status} />
            </div>
            {simple.benchmark.hasMetrics ? (
              <div style={{ display: 'flex', gap: '1.25rem', flexWrap: 'wrap', marginTop: '0.45rem' }}>
                <span style={{ fontSize: '0.8rem', color: 'var(--text-secondary)' }}>
                  TRTR ({simple.benchmark.metricName}): <strong style={{ color: 'var(--text-primary)' }}>{metricText(simple.benchmark.trtr)}</strong>
                </span>
                <span style={{ fontSize: '0.8rem', color: 'var(--text-secondary)' }}>
                  TSTR ({simple.benchmark.metricName}): <strong style={{ color: 'var(--text-primary)' }}>{metricText(simple.benchmark.tstr)}</strong>
                </span>
              </div>
            ) : (
              <p style={{ margin: '0.35rem 0 0', fontSize: '0.8rem', color: 'var(--text-secondary)' }}>
                {simple.benchmark.summary}
              </p>
            )}
          </CardContent>
        </Card>
      )}

      {/* C. Important Findings */}
      {!summary.legacy && simple.findings.length > 0 && (
        <Card>
          <CardContent style={{ padding: '1.05rem 1.25rem' }}>
            <h4 style={{ margin: '0 0 0.5rem', fontSize: '0.9rem', fontWeight: 600, color: 'var(--text-primary)' }}>
              Important Findings
            </h4>
            <ul style={{ margin: 0, paddingLeft: '1.15rem', display: 'flex', flexDirection: 'column', gap: '0.3rem', fontSize: '0.82rem', color: 'var(--text-secondary)' }}>
              {simple.findings.map((finding, idx) => (
                <li key={idx}>{finding}</li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}

      {/* Optional toggle for technical details */}
      {!summary.legacy && (
        <div style={{ display: 'flex', justifyContent: 'flex-start', paddingTop: '0.15rem' }}>
          <button
            type="button"
            onClick={() => setShowDetails((prev) => !prev)}
            style={{
              background: 'none',
              border: '1px solid var(--border-subtle)',
              borderRadius: 'var(--radius-sm)',
              padding: '0.4rem 0.75rem',
              cursor: 'pointer',
              color: 'var(--text-secondary)',
              fontSize: '0.78rem',
              fontWeight: 500,
            }}
          >
            {showDetails ? 'Hide technical details' : 'Show technical details'}
          </button>
        </div>
      )}

      {!summary.legacy && showDetails && (
        <>
          {/* Provenance & Evaluation Mode */}
          <Card>
            <CardContent style={{ padding: '1.25rem' }}>
              <SectionHeading
                title="Provenance & Evaluation Mode"
                subtitle="Uploaded reference datasets are not automatically verified as real-world observations."
              />
              {strictSplitFailed && (
                <div style={{ marginBottom: '0.75rem', padding: '0.65rem 0.75rem', borderRadius: 'var(--radius-sm)', backgroundColor: 'rgba(239, 68, 68, 0.1)', border: '1px solid rgba(239, 68, 68, 0.25)', fontSize: '0.78rem', color: 'var(--error-color)' }}>
                  <strong>Strict validation failed closed:</strong> {report.strict_split_error || 'Pre-training holdout split could not be performed.'}
                </div>
              )}
              {promptConflicts.length > 0 && (
                <div style={{ marginBottom: '0.75rem', padding: '0.65rem 0.75rem', borderRadius: 'var(--radius-sm)', backgroundColor: 'rgba(245, 158, 11, 0.08)', border: '1px solid rgba(245, 158, 11, 0.2)', fontSize: '0.78rem', color: 'var(--warning-color)' }}>
                  <strong>Prompt vs Uploaded Schema Notice:</strong>
                  <ul style={{ margin: '0.25rem 0 0', paddingLeft: '1.25rem' }}>
                    {promptConflicts.map((msg, i) => <li key={i}>{msg}</li>)}
                  </ul>
                </div>
              )}
              {acceptanceDecision.summary && (
                <p style={{ margin: '0 0 0.75rem', fontSize: '0.78rem', color: 'var(--text-secondary)' }}>
                  <strong>Acceptance policy ({acceptanceDecision.policy_profile || 'none'}):</strong> {acceptanceDecision.summary}
                </p>
              )}
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: '0.65rem', fontSize: '0.8rem' }}>
                <div><span style={{ color: 'var(--text-muted)' }}>Evaluation Mode: </span><strong>{evaluationModeLabel(report.evaluation_mode || provenance.evaluation_mode)}</strong></div>
                <div><span style={{ color: 'var(--text-muted)' }}>Evidence Category: </span><strong>{evidenceCategoryLabel(report.evidence_category || acceptanceDecision.evidence_category || provenance.evidence_category)}</strong></div>
                <div><span style={{ color: 'var(--text-muted)' }}>Evaluation Protocol: </span><strong>{metricText(report.evaluation_protocol || provenance.evaluation_protocol)}</strong></div>
                <div><span style={{ color: 'var(--text-muted)' }}>Holdout Isolated: </span><strong>{provenance.holdout_isolated ? 'Yes (pre-split)' : 'No'}</strong></div>
                {isPromptSeed && (
                  <>
                    <div><span style={{ color: 'var(--text-muted)' }}>Requested Seed Rows: </span><strong>{metricText(provenance.requested_seed_rows)}</strong></div>
                    <div><span style={{ color: 'var(--text-muted)' }}>Actual Seed Rows: </span><strong>{metricText(provenance.actual_seed_rows ?? provenance.row_count)}</strong></div>
                    <div><span style={{ color: 'var(--text-muted)' }}>Requested Synthetic Output Rows: </span><strong>{metricText(provenance.requested_synthetic_rows ?? execMeta.synthetic_dimensions?.rows)}</strong></div>
                  </>
                )}
                <div><span style={{ color: 'var(--text-muted)' }}>Reference Role: </span><strong>{metricText(provenance.dataset_role)}</strong></div>
                <div><span style={{ color: 'var(--text-muted)' }}>Provenance Declaration: </span><strong>{metricText(provenance.provenance_declaration)}</strong></div>
                <div><span style={{ color: 'var(--text-muted)' }}>Run ID: </span><code>{shortHash(report.evaluation_run_id || provenance.evaluation_run_id, 16)}</code></div>
                <div><span style={{ color: 'var(--text-muted)' }}>Schema Fingerprint: </span><code>{shortHash(provenance.schema_fingerprint, 16)}</code></div>
                <div><span style={{ color: 'var(--text-muted)' }}>Artifact SHA-256: </span><code>{shortHash(provenance.artifact_sha256 || execMeta.artifact_sha256, 16)}</code></div>
                {provenance.train_rows != null && (
                  <div><span style={{ color: 'var(--text-muted)' }}>Split Sizes: </span><strong>{provenance.train_rows} train{provenance.validation_rows ? ` / ${provenance.validation_rows} val` : ''} / {provenance.holdout_rows} holdout</strong></div>
                )}
                {splitMeta.split_scheme && (
                  <div><span style={{ color: 'var(--text-muted)' }}>Split Scheme: </span><strong>{splitMeta.split_scheme} (stratified: {splitMeta.stratified ? 'yes' : 'no'}, seed: {metricText(splitMeta.random_seed)})</strong></div>
                )}
                {splitMeta.train_indices_sha256 && (
                  <div><span style={{ color: 'var(--text-muted)' }}>Train Index Hash: </span><code>{shortHash(splitMeta.train_indices_sha256, 12)}</code></div>
                )}
                {splitMeta.holdout_indices_sha256 && (
                  <div><span style={{ color: 'var(--text-muted)' }}>Holdout Index Hash: </span><code>{shortHash(splitMeta.holdout_indices_sha256, 12)}</code></div>
                )}
              </div>
              {(qual.qualification_status || prep.preparation_mode || generator.fallback_reason) && (
                <div style={{ marginTop: '0.85rem', paddingTop: '0.75rem', borderTop: '1px solid var(--border-subtle)', fontSize: '0.78rem', display: 'flex', flexDirection: 'column', gap: '0.35rem' }}>
                  {qual.qualification_status && (
                    <div><span style={{ color: 'var(--text-muted)' }}>Dataset Qualification: </span><strong style={{ color: componentStatusColor(qual.qualification_status === 'READY' ? 'COMPLETED' : qual.qualification_status === 'UNSUITABLE' ? 'FAILED' : 'WARNING') }}>{qual.qualification_status}</strong>{Array.isArray(qual.reasons) && qual.reasons.length ? ` — ${qual.reasons.join('; ')}` : ''}</div>
                  )}
                  {prep.preparation_mode && (
                    <div>
                      <span style={{ color: 'var(--text-muted)' }}>Preparation: </span>
                      <strong>{prep.preparation_mode}</strong> ({prep.transformation_count || 0} transform(s), fit scope: <code>{prep.fit_scope || 'unknown'}</code>, original {Array.isArray(prep.original_shape) ? `${prep.original_shape[0]}×${prep.original_shape[1]}` : '—'} → prepared {Array.isArray(prep.prepared_shape) ? `${prep.prepared_shape[0]}×${prep.prepared_shape[1]}` : '—'})
                    </div>
                  )}
                  {Array.isArray(prep.transformations) && prep.transformations.length > 0 && (
                    <div style={{ color: 'var(--text-secondary)', fontSize: '0.74rem' }}>
                      Transforms applied: {prep.transformations.map((t: JsonRecord) => `${t.step_name} (${t.rows_affected} rows / ${t.columns_affected} cols)`).join(' · ')}
                    </div>
                  )}
                  {generator.fallback_reason && (
                    <div style={{ color: 'var(--warning-color)' }}>
                      <strong>Generator fallback reason:</strong> {generator.fallback_reason}
                    </div>
                  )}
                </div>
              )}
            </CardContent>
          </Card>

          {/* Policy Checks */}
          {Array.isArray(acceptanceDecision.checks) && acceptanceDecision.checks.length > 0 && (
            <Card>
              <CardContent style={{ padding: '1.25rem' }}>
                <SectionHeading title="Acceptance Policy Checks" status={acceptanceStatus} />
                <div style={{ overflowX: 'auto' }}>
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.78rem' }}>
                    <thead>
                      <tr style={{ borderBottom: '1px solid var(--border-subtle)', textAlign: 'left', color: 'var(--text-muted)' }}>
                        <th style={{ padding: '0.45rem' }}>Criterion</th>
                        <th style={{ padding: '0.45rem' }}>Component</th>
                        <th style={{ padding: '0.45rem' }}>Actual</th>
                        <th style={{ padding: '0.45rem' }}>Threshold</th>
                        <th style={{ padding: '0.45rem' }}>Result</th>
                        <th style={{ padding: '0.45rem' }}>Reason</th>
                      </tr>
                    </thead>
                    <tbody>
                      {acceptanceDecision.checks.map((c: JsonRecord, idx: number) => (
                        <tr key={`${c.criterion}-${idx}`} style={{ borderBottom: '1px solid var(--border-subtle)' }}>
                          <td style={{ padding: '0.45rem', fontWeight: 500 }}>{c.criterion}</td>
                          <td style={{ padding: '0.45rem' }}>{c.component}</td>
                          <td style={{ padding: '0.45rem', fontFamily: 'monospace' }}>{metricText(c.actual_value)}</td>
                          <td style={{ padding: '0.45rem', fontFamily: 'monospace' }}>{metricText(c.threshold)}</td>
                          <td style={{ padding: '0.45rem', fontWeight: 600, color: componentStatusColor(c.status) }}>{c.status}</td>
                          <td style={{ padding: '0.45rem', color: 'var(--text-secondary)' }}>{c.reason}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </CardContent>
            </Card>
          )}

          {/* Schema & Data Quality */}
          <Card>
            <CardContent style={{ padding: '1.25rem' }}>
              <SectionHeading title="Schema Fidelity" status={schema.status} subtitle="Structural alignment, type families, and nullability." />
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '0.65rem', fontSize: '0.8rem', marginBottom: '0.5rem' }}>
                <div>Rows (ref / synth): <strong>{metricText(schema.real_row_count)} / {metricText(schema.synthetic_row_count)}</strong></div>
                <div>Columns (ref / synth): <strong>{metricText(schema.real_column_count)} / {metricText(schema.synthetic_column_count)}</strong></div>
                <div>Missing cols: <strong>{metricText(schema.missing_columns)}</strong></div>
                <div>Extra cols: <strong>{metricText(schema.unexpected_columns)}</strong></div>
                <div>Issues: <strong>{metricText(schema.issues)}</strong></div>
              </div>
            </CardContent>
          </Card>

          {dataQuality.metrics && (
            <Card>
              <CardContent style={{ padding: '1.25rem' }}>
                <SectionHeading title="Data Quality" status={dataQuality.status} subtitle="Duplicates, missingness patterns, invalid numeric values, and rare categories." />
                <div style={{ overflowX: 'auto' }}>
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.78rem' }}>
                    <thead>
                      <tr style={{ borderBottom: '1px solid var(--border-subtle)', textAlign: 'left', color: 'var(--text-muted)' }}>
                        <th style={{ padding: '0.5rem' }}>Metric</th>
                        <th style={{ padding: '0.5rem' }}>Value</th>
                        <th style={{ padding: '0.5rem' }}>Measures</th>
                        <th style={{ padding: '0.5rem' }}>Better</th>
                        <th style={{ padding: '0.5rem' }}>Interpretation</th>
                      </tr>
                    </thead>
                    <tbody>
                      <MetricRow
                        name="Duplicate rate (ref / synth)"
                        value={`${metricText(dataQuality.metrics.duplicates?.reference_duplicate_rate)} / ${metricText(dataQuality.metrics.duplicates?.synthetic_duplicate_rate)}`}
                        measures="Fraction of exact duplicate rows"
                        direction="Closer to reference"
                        interpretation="Elevated synthetic duplicates may indicate memorization or mode collapse."
                      />
                      <MetricRow
                        name="Missingness pattern similarity"
                        value={metricText(dataQuality.metrics.missingness?.missingness_pattern_similarity)}
                        measures="1 - TVD over row-level null signatures"
                        direction="Higher (closer to 1)"
                        interpretation="Compares co-missingness across columns, not just column totals."
                      />
                      <MetricRow
                        name="Invalid / non-finite numeric values"
                        value={metricText(dataQuality.metrics.invalid_values?.total_invalid_or_non_finite_numeric)}
                        measures="Count of NaN-coerced or Inf numeric outputs"
                        direction="Lower (0 ideal)"
                        interpretation="Values that cannot be parsed as finite numbers."
                      />
                    </tbody>
                  </table>
                </div>
              </CardContent>
            </Card>
          )}

          {/* Statistical Fidelity */}
          {statColumns.length > 0 && (
            <Card>
              <CardContent style={{ padding: '1.25rem' }}>
                <SectionHeading
                  title="Statistical Fidelity"
                  status={statistical.status}
                  subtitle="Original-unit numeric Wasserstein distances, datetime Wasserstein (days), and categorical TVD [0, 1]."
                />
                <div style={{ overflowX: 'auto' }}>
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.78rem' }}>
                    <thead>
                      <tr style={{ borderBottom: '1px solid var(--border-subtle)', textAlign: 'left', color: 'var(--text-muted)' }}>
                        <th style={{ padding: '0.45rem' }}>Column</th>
                        <th style={{ padding: '0.45rem' }}>Type</th>
                        <th style={{ padding: '0.45rem' }}>Primary Distance (lower closer)</th>
                        <th style={{ padding: '0.45rem' }}>Missing Δ</th>
                        <th style={{ padding: '0.45rem' }}>Extra Detail</th>
                      </tr>
                    </thead>
                    <tbody>
                      {statColumns.slice(0, 30).map(([name, col]) => (
                        <tr key={name} style={{ borderBottom: '1px solid var(--border-subtle)' }}>
                          <td style={{ padding: '0.45rem', fontWeight: 500 }}>{name}</td>
                          <td style={{ padding: '0.45rem' }}>{col.type || col.status}</td>
                          <td style={{ padding: '0.45rem', fontFamily: 'monospace' }}>
                            {col.type === 'numeric'
                              ? `W1: ${metricText(col.wasserstein_distance)}`
                              : col.type === 'datetime'
                                ? `W1: ${metricText(col.wasserstein_distance_days)} d`
                                : col.type === 'categorical'
                                  ? `TVD: ${metricText(col.total_variation_distance)}`
                                  : col.reason || 'Unavailable'}
                          </td>
                          <td style={{ padding: '0.45rem', fontFamily: 'monospace' }}>{metricText(col.missing_rate_difference)}</td>
                          <td style={{ padding: '0.45rem', color: 'var(--text-secondary)' }}>
                            {col.type === 'numeric'
                              ? `mean Δ=${metricText(col.mean_difference)}, std Δ=${metricText(col.standard_deviation_difference)}`
                              : col.type === 'categorical'
                                ? `unseen=${metricText(col.unseen_synthetic_category_count)}, rare kept=${metricText(col.rare_category_preservation_rate)}`
                                : col.type === 'datetime'
                                  ? `median Δ=${metricText(col.median_difference_days)} d`
                                  : '—'}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                {categoryChartData.length > 0 && sampleCategoryColumn && (
                  <div style={{ marginTop: '1rem' }}>
                    <p style={{ fontSize: '0.78rem', color: 'var(--text-secondary)', marginBottom: '0.4rem' }}>
                      Distribution comparison (%): <strong>{sampleCategoryColumn[0]}</strong> (top categories)
                    </p>
                    <div style={{ width: '100%', height: 220 }}>
                      <ResponsiveContainer>
                        <BarChart data={categoryChartData}>
                          <CartesianGrid strokeDasharray="3 3" stroke="var(--border-subtle)" />
                          <XAxis dataKey="category" tick={{ fontSize: 11 }} />
                          <YAxis tick={{ fontSize: 11 }} unit="%" />
                          <Tooltip />
                          <Legend />
                          <Bar dataKey="reference" name="Reference %" fill="#3b82f6" />
                          <Bar dataKey="synthetic" name="Synthetic %" fill="#10b981" />
                        </BarChart>
                      </ResponsiveContainer>
                    </div>
                  </div>
                )}

                {corrData.length > 0 && (
                  <div style={{ marginTop: '1rem' }}>
                    <p style={{ fontSize: '0.78rem', color: 'var(--text-secondary)', marginBottom: '0.4rem' }}>
                      Pairwise association comparison (largest differences first)
                    </p>
                    <div style={{ width: '100%', height: 230 }}>
                      <ResponsiveContainer>
                        <BarChart data={corrData}>
                          <CartesianGrid strokeDasharray="3 3" stroke="var(--border-subtle)" />
                          <XAxis dataKey="pair" tick={{ fontSize: 10 }} />
                          <YAxis domain={[-1, 1]} tick={{ fontSize: 11 }} />
                          <Tooltip />
                          <Legend />
                          <Bar dataKey="reference" name="Reference" fill="#6366f1" />
                          <Bar dataKey="synthetic" name="Synthetic" fill="#f59e0b" />
                        </BarChart>
                      </ResponsiveContainer>
                    </div>
                  </div>
                )}
              </CardContent>
            </Card>
          )}

          {/* Privacy Risk Indicators */}
          {privacy.metrics && (
            <Card>
              <CardContent style={{ padding: '1.25rem' }}>
                <SectionHeading
                  title="Privacy Risk Indicators"
                  status={privacy.status}
                  subtitle="Empirical disclosure indicators ONLY — not differential privacy or anonymity guarantees. BLAKE2b hashing is an equality key, not anonymization."
                />
                <div style={{ overflowX: 'auto' }}>
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.78rem' }}>
                    <thead>
                      <tr style={{ borderBottom: '1px solid var(--border-subtle)', textAlign: 'left', color: 'var(--text-muted)' }}>
                        <th style={{ padding: '0.5rem' }}>Metric</th>
                        <th style={{ padding: '0.5rem' }}>Value</th>
                        <th style={{ padding: '0.5rem' }}>Measures</th>
                        <th style={{ padding: '0.5rem' }}>Better</th>
                        <th style={{ padding: '0.5rem' }}>Interpretation</th>
                      </tr>
                    </thead>
                    <tbody>
                      <MetricRow
                        name="Exact row matches"
                        value={`${metricText(privacy.metrics.exact_match?.synthetic_rows_with_real_match)} (${metricText(privacy.metrics.exact_match?.synthetic_row_match_rate)})`}
                        measures="Synthetic rows identical to a reference row across all columns"
                        direction="Lower (0 preferred)"
                        interpretation="Direct reproduction indicator. Zero matches do not prove anonymity."
                      />
                      <MetricRow
                        name="Rare-record exact matches"
                        value={metricText(privacy.metrics.rare_record_exposure?.rare_reference_records_matched_exactly)}
                        measures="Unique/rare reference records reproduced verbatim"
                        direction="Lower (0 preferred)"
                        interpretation="Highlights potential memorization of outlier individuals."
                      />
                      <MetricRow
                        name="Complete-record NN Gower (p05 / p50)"
                        value={`${metricText(privacy.metrics.nearest_neighbor_distance?.distance_quantiles?.['0.05'])} / ${metricText(privacy.metrics.nearest_neighbor_distance?.distance_quantiles?.['0.5'])}`}
                        measures="Distance to closest complete reference record [0, 1]"
                        direction="Higher (less similar)"
                        interpretation="Compare with reference leave-one-out baseline; no universal cutoff exists."
                      />
                      <MetricRow
                        name="Reference LOO baseline (p05 / p50)"
                        value={`${metricText(privacy.metrics.nearest_neighbor_distance?.reference_baseline_quantiles?.['0.05'])} / ${metricText(privacy.metrics.nearest_neighbor_distance?.reference_baseline_quantiles?.['0.5'])}`}
                        measures="Natural spacing between reference records"
                        direction="Context baseline"
                        interpretation="Synthetic NN distances far below this baseline suggest possible memorization."
                      />
                      <MetricRow
                        name="Attribute disclosure indicator"
                        value={privacy.metrics.attribute_disclosure?.status === 'COMPLETED'
                          ? `lift=${metricText(privacy.metrics.attribute_disclosure?.lift_over_majority_baseline)}`
                          : privacy.metrics.attribute_disclosure?.status || 'SKIPPED'}
                        measures="Empirical QI → sensitive attribute prediction lift"
                        direction="Lower"
                        interpretation={privacy.metrics.attribute_disclosure?.reason || 'Positive lift indicates empirical inference signal.'}
                      />
                    </tbody>
                  </table>
                </div>

                {nnHistogram.length > 0 && (
                  <div style={{ marginTop: '1rem' }}>
                    <p style={{ fontSize: '0.78rem', color: 'var(--text-secondary)', marginBottom: '0.4rem' }}>
                      Complete-record nearest-neighbor Gower distance distribution (synthetic → reference)
                    </p>
                    <div style={{ width: '100%', height: 210 }}>
                      <ResponsiveContainer>
                        <BarChart data={nnHistogram}>
                          <CartesianGrid strokeDasharray="3 3" stroke="var(--border-subtle)" />
                          <XAxis dataKey="label" tick={{ fontSize: 10 }} />
                          <YAxis tick={{ fontSize: 11 }} />
                          <Tooltip />
                          <Bar dataKey="count" name="Synthetic rows" fill="#8b5cf6" />
                        </BarChart>
                      </ResponsiveContainer>
                    </div>
                  </div>
                )}
              </CardContent>
            </Card>
          )}

          {/* ML Utility */}
          <Card>
            <CardContent style={{ padding: '1.25rem' }}>
              <SectionHeading
                title={isPromptSeed ? 'ML Utility — LLM Seed Evaluation' : 'ML Utility (TRTR vs TSTR)'}
                status={ml.status}
                subtitle={
                  isPromptSeed
                    ? 'Seed TRTR (Train on Seed, Test on Seed) vs Seed TSTR (Train on Synthetic, Test on Seed).'
                    : 'Task-dependent utility only; cannot establish universal synthetic data quality.'
                }
              />
              {isPromptSeed && (
                <div style={{ marginBottom: '0.75rem', padding: '0.65rem 0.75rem', borderRadius: 'var(--radius-sm)', backgroundColor: 'rgba(245, 158, 11, 0.1)', border: '1px solid rgba(245, 158, 11, 0.25)', fontSize: '0.76rem', color: 'var(--warning-color)' }}>
                  {ml.provenance_notice || 'This ML Utility evaluation measures predictive pattern preservation against an LLM-generated seed dataset. It does not establish real-world predictive utility or validate the seed against independently collected data.'}
                </div>
              )}
              {ml.status === 'COMPLETED' ? (
                <>
                  <p style={{ fontSize: '0.78rem', color: 'var(--text-secondary)', marginTop: 0 }}>
                    Target: <strong>{ml.target_column}</strong> ({ml.task}) • Holdout isolated:{' '}
                    <strong>{ml.holdout_isolated ? 'Yes (pre-split)' : 'No'}</strong> • Sizes:{' '}
                    <strong>{ml.train_size ?? ml.dataset_sizes?.real_training_rows} train / {ml.holdout_size ?? ml.dataset_sizes?.real_test_rows} holdout</strong> •
                    Synth train: <strong>{ml.dataset_sizes?.synthetic_training_rows}</strong>
                    {ml.dataset_sizes?.training_size_matched
                      ? ` (size-matched from ${ml.dataset_sizes?.original_synthetic_training_rows})`
                      : ''} •
                    Seed: <strong>{metricText(ml.random_seed ?? ml.configuration?.random_seed)}</strong>
                  </p>
                  {Array.isArray(ml.leakage_heuristics) && ml.leakage_heuristics.length > 0 && (
                    <div style={{ marginBottom: '0.6rem', padding: '0.5rem 0.65rem', borderRadius: 'var(--radius-sm)', backgroundColor: 'rgba(245, 158, 11, 0.08)', border: '1px solid rgba(245, 158, 11, 0.2)', fontSize: '0.74rem', color: 'var(--warning-color)' }}>
                      <strong>Target Leakage Heuristics (not exhaustive):</strong> {ml.leakage_heuristics.map((h: JsonRecord) => h.message).join(' ')}
                    </div>
                  )}
                  {mlData.length > 0 && (
                    <div style={{ width: '100%', height: 220, marginBottom: '0.75rem' }}>
                      <ResponsiveContainer>
                        <BarChart data={mlData}>
                          <CartesianGrid strokeDasharray="3 3" stroke="var(--border-subtle)" />
                          <XAxis dataKey="metric" tick={{ fontSize: 11 }} />
                          <YAxis tick={{ fontSize: 11 }} />
                          <Tooltip />
                          <Legend />
                          <Bar dataKey="reference" name={isPromptSeed ? 'Seed TRTR' : 'TRTR (Reference)'} fill="#3b82f6" />
                          <Bar dataKey="synthetic" name={isPromptSeed ? 'Seed TSTR' : 'TSTR (Synthetic)'} fill="#10b981" />
                        </BarChart>
                      </ResponsiveContainer>
                    </div>
                  )}
                  {mlDiffEntries.length > 0 && (
                    <div style={{ overflowX: 'auto', marginBottom: '0.5rem' }}>
                      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.76rem' }}>
                        <thead>
                          <tr style={{ borderBottom: '1px solid var(--border-subtle)', textAlign: 'left', color: 'var(--text-muted)' }}>
                            <th style={{ padding: '0.4rem' }}>Metric</th>
                            <th style={{ padding: '0.4rem' }}>{isPromptSeed ? 'Seed TRTR' : 'TRTR'}</th>
                            <th style={{ padding: '0.4rem' }}>{isPromptSeed ? 'Seed TSTR' : 'TSTR'}</th>
                            <th style={{ padding: '0.4rem' }}>Δ (TSTR − TRTR)</th>
                            <th style={{ padding: '0.4rem' }}>Direction</th>
                          </tr>
                        </thead>
                        <tbody>
                          {mlDiffEntries.map(([name, diff]) => (
                            <tr key={name} style={{ borderBottom: '1px solid var(--border-subtle)' }}>
                              <td style={{ padding: '0.4rem', fontWeight: 500 }}>{name}</td>
                              <td style={{ padding: '0.4rem', fontFamily: 'monospace' }}>{metricText(diff.trtr)}</td>
                              <td style={{ padding: '0.4rem', fontFamily: 'monospace' }}>{metricText(diff.tstr)}</td>
                              <td style={{ padding: '0.4rem', fontFamily: 'monospace' }}>{metricText(diff.delta_tstr_minus_trtr)}</td>
                              <td style={{ padding: '0.4rem', color: 'var(--text-secondary)' }}>{diff.direction === 'lower_is_better' ? 'Lower is better' : 'Higher is better'}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                  {ml.multi_seed_summary && (
                    <p style={{ fontSize: '0.75rem', color: 'var(--text-secondary)' }}>
                      Multi-seed evaluation completed ({ml.configuration?.random_seeds?.length} seeds).
                    </p>
                  )}
                </>
              ) : (
                <p style={{ fontSize: '0.8rem', color: 'var(--text-secondary)', margin: 0 }}>
                  <strong>{ml.status === 'NOT_EVALUATED' ? `NOT_EVALUATED${ml.reason_code ? ` (${ml.reason_code})` : ''}: ` : ''}</strong>
                  {ml.reason || ml.errors?.[0]?.message || ml.warnings?.[0] || 'ML utility was not executed for this run.'}
                </p>
              )}
            </CardContent>
          </Card>

          {/* Independent Benchmark ML Utility (kept strictly separate from seed ML utility) */}
          {Object.keys(benchmarkEval).length > 0 && (
            <Card>
              <CardContent style={{ padding: '1.25rem' }}>
                <SectionHeading
                  title="Independent Benchmark ML Utility"
                  status={benchmarkEval.status}
                  subtitle="External public benchmark TRTR vs TSTR — never combined with LLM seed scores and never used to train SDV."
                />
                <div style={{ marginBottom: '0.75rem', padding: '0.6rem 0.75rem', borderRadius: 'var(--radius-sm)', backgroundColor: 'var(--bg-secondary)', border: '1px solid var(--border-subtle)', fontSize: '0.75rem', color: 'var(--text-secondary)' }}>
                  <div>
                    <strong>{benchProv.dataset_name || benchProv.benchmark_id || 'Public benchmark'}</strong>
                    {benchProv.benchmark_source ? ` • ${benchProv.benchmark_source}` : ''}
                    {benchProv.benchmark_version ? ` (v${benchProv.benchmark_version})` : ''}
                    {benchProv.license ? ` • License: ${benchProv.license}` : ''}
                  </div>
                  {benchProv.citation && <div style={{ fontSize: '0.71rem', color: 'var(--text-muted)' }}>Citation: {benchProv.citation}</div>}
                  <div style={{ fontSize: '0.71rem', color: 'var(--text-muted)' }}>
                    SHA-256: <code>{shortHash(benchProv.file_sha256, 16)}</code> • Downloaded: {benchProv.download_timestamp || '—'}
                    {benchProv.feature_mapping && Object.keys(benchProv.feature_mapping).length > 0
                      ? ` • Mapping: ${Object.entries(benchProv.feature_mapping).map(([b, s]) => `${b}←${s}`).join(', ')}`
                      : ''}
                  </div>
                </div>
                {benchmarkEval.status === 'COMPLETED' ? (
                  <>
                    <p style={{ fontSize: '0.78rem', color: 'var(--text-secondary)', marginTop: 0 }}>
                      Target: <strong>{benchmarkEval.target_column}</strong> ({benchmarkEval.task}) • Evidence:{' '}
                      <strong>{evidenceCategoryLabel(benchmarkEval.evidence_category || 'D_INDEPENDENT_BENCHMARK')}</strong> • Sizes:{' '}
                      <strong>{benchmarkEval.train_size} train / {benchmarkEval.holdout_size} holdout</strong> •
                      Synth train: <strong>{benchmarkEval.dataset_sizes?.synthetic_training_rows}</strong>
                      {benchmarkEval.dataset_sizes?.training_size_matched
                        ? ` (size-matched from ${benchmarkEval.dataset_sizes?.original_synthetic_training_rows})`
                        : ''}
                    </p>
                    {benchChartData.length > 0 && (
                      <div style={{ width: '100%', height: 220, marginBottom: '0.75rem' }}>
                        <ResponsiveContainer>
                          <BarChart data={benchChartData}>
                            <CartesianGrid strokeDasharray="3 3" stroke="var(--border-subtle)" />
                            <XAxis dataKey="metric" tick={{ fontSize: 11 }} />
                            <YAxis tick={{ fontSize: 11 }} />
                            <Tooltip />
                            <Legend />
                            <Bar dataKey="reference" name="Benchmark TRTR" fill="#6366f1" />
                            <Bar dataKey="synthetic" name="Benchmark TSTR" fill="#0ea5e9" />
                          </BarChart>
                        </ResponsiveContainer>
                      </div>
                    )}
                    {benchDiffEntries.length > 0 && (
                      <div style={{ overflowX: 'auto' }}>
                        <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.76rem' }}>
                          <thead>
                            <tr style={{ borderBottom: '1px solid var(--border-subtle)', textAlign: 'left', color: 'var(--text-muted)' }}>
                              <th style={{ padding: '0.4rem' }}>Metric</th>
                              <th style={{ padding: '0.4rem' }}>Benchmark TRTR</th>
                              <th style={{ padding: '0.4rem' }}>Benchmark TSTR</th>
                              <th style={{ padding: '0.4rem' }}>Δ (TSTR − TRTR)</th>
                              <th style={{ padding: '0.4rem' }}>Direction</th>
                            </tr>
                          </thead>
                          <tbody>
                            {benchDiffEntries.map(([name, diff]) => (
                              <tr key={name} style={{ borderBottom: '1px solid var(--border-subtle)' }}>
                                <td style={{ padding: '0.4rem', fontWeight: 500 }}>{name}</td>
                                <td style={{ padding: '0.4rem', fontFamily: 'monospace' }}>{metricText(diff.trtr)}</td>
                                <td style={{ padding: '0.4rem', fontFamily: 'monospace' }}>{metricText(diff.tstr)}</td>
                                <td style={{ padding: '0.4rem', fontFamily: 'monospace' }}>{metricText(diff.delta_tstr_minus_trtr)}</td>
                                <td style={{ padding: '0.4rem', color: 'var(--text-secondary)' }}>{diff.direction === 'lower_is_better' ? 'Lower is better' : 'Higher is better'}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                    <p style={{ fontSize: '0.72rem', color: 'var(--text-muted)', marginTop: '0.6rem', marginBottom: 0 }}>
                      {benchmarkEval.provenance_notice}
                    </p>
                  </>
                ) : (
                  <p style={{ fontSize: '0.8rem', color: 'var(--text-secondary)', margin: 0 }}>
                    <strong>{benchmarkEval.status === 'NOT_EVALUATED' ? `NOT_EVALUATED${benchmarkEval.reason_code ? ` (${benchmarkEval.reason_code})` : ''}: ` : ''}</strong>
                    {benchmarkEval.reason || 'Independent benchmark evaluation was not completed.'}
                  </p>
                )}
              </CardContent>
            </Card>
          )}

          {/* Robustness & Constraints */}
          {robustness.metrics && (
            <Card>
              <CardContent style={{ padding: '1.25rem' }}>
                <SectionHeading
                  title="Robustness & Constraint Checks"
                  status={robustness.status}
                  subtitle="Checks non-null rules, numeric range bounds, categorical allowed domains, and uniqueness constraints."
                />
                <p style={{ fontSize: '0.8rem', color: 'var(--text-secondary)', marginTop: 0 }}>
                  Passed <strong>{robustness.metrics.passed_constraints}</strong> / {robustness.metrics.total_constraints_checked} checks •{' '}
                  Total violations: <strong>{robustness.metrics.total_violations}</strong> •{' '}
                  Violation rate: <strong>{metricText(robustness.metrics.overall_violation_rate)}</strong>
                </p>
              </CardContent>
            </Card>
          )}

          {/* Optimization History */}
          {history.length > 0 && (
            <Card>
              <CardContent style={{ padding: '1.25rem' }}>
                <SectionHeading
                  title="Optimization History"
                  subtitle={`Best iteration selected: #${report.best_iteration ?? 0}`}
                />
                <div style={{ overflowX: 'auto' }}>
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.78rem' }}>
                    <thead>
                      <tr style={{ borderBottom: '1px solid var(--border-subtle)', textAlign: 'left', color: 'var(--text-muted)' }}>
                        <th style={{ padding: '0.45rem' }}>Iteration</th>
                        <th style={{ padding: '0.45rem' }}>Generator</th>
                        <th style={{ padding: '0.45rem' }}>Eval Status</th>
                        <th style={{ padding: '0.45rem' }}>Acceptance</th>
                        <th style={{ padding: '0.45rem' }}>Exact Match Rate</th>
                        <th style={{ padding: '0.45rem' }}>Selected</th>
                      </tr>
                    </thead>
                    <tbody>
                      {history.map((item) => (
                        <tr key={item.iteration} style={{ borderBottom: '1px solid var(--border-subtle)' }}>
                          <td style={{ padding: '0.45rem' }}>#{item.iteration}</td>
                          <td style={{ padding: '0.45rem' }}>{item.generator_metadata?.actual_generator || item.plan?.selected_model || '—'}</td>
                          <td style={{ padding: '0.45rem', color: componentStatusColor(item.evaluation_status) }}>{item.evaluation_status}</td>
                          <td style={{ padding: '0.45rem', color: componentStatusColor(item.acceptance_status) }}>{item.acceptance_status}</td>
                          <td style={{ padding: '0.45rem', fontFamily: 'monospace' }}>{metricText(item.objective_summary?.exact_match_rate)}</td>
                          <td style={{ padding: '0.45rem', fontWeight: 600 }}>{item.is_best ? 'Best' : ''}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </CardContent>
            </Card>
          )}

          {/* Warnings, Limitations & Reproducibility */}
          <Card>
            <CardContent style={{ padding: '1.25rem' }}>
              <SectionHeading title="Warnings, Limitations & Reproducibility" />
              {warnings.length > 0 && (
                <div style={{ marginBottom: '0.75rem' }}>
                  <strong style={{ fontSize: '0.78rem', color: 'var(--warning-color)' }}>Warnings</strong>
                  <ul style={{ margin: '0.25rem 0 0', paddingLeft: '1.2rem', fontSize: '0.76rem', color: 'var(--text-secondary)' }}>
                    {warnings.slice(0, 10).map((w, idx) => <li key={idx}>{w}</li>)}
                  </ul>
                </div>
              )}
              {limitations.length > 0 && (
                <div style={{ marginBottom: '0.75rem' }}>
                  <strong style={{ fontSize: '0.78rem', color: 'var(--text-primary)' }}>Limitations</strong>
                  <ul style={{ margin: '0.25rem 0 0', paddingLeft: '1.2rem', fontSize: '0.76rem', color: 'var(--text-secondary)' }}>
                    {limitations.map((l, idx) => <li key={idx}>{l}</li>)}
                  </ul>
                </div>
              )}
              <div style={{ fontSize: '0.74rem', color: 'var(--text-muted)' }}>
                Runtime: {metricText(execMeta.runtime_seconds)}s • Python: {execMeta.runtime_environment?.python_version || '—'} •
                Timestamp: {execMeta.timestamp_utc || '—'} •
                Seed: {metricText(execMeta.evaluation_configuration?.random_seed)}
              </div>
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
