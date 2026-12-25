import React from 'react';
import { Card, CardContent } from '../ui/Card';
import { buildSimplifiedReport, simpleStatusColor } from '../../lib/evaluationPresentation.mjs';

type JsonRecord = Record<string, any>;

interface EvaluationReportViewProps {
  report: JsonRecord;
  datasetName?: string;
  generationComplete?: boolean;
}

const StatusPill: React.FC<{ label: string }> = ({ label }) => (
  <span style={{
    display: 'inline-flex', alignItems: 'center', padding: '0.2rem 0.55rem',
    borderRadius: '999px', fontSize: '0.72rem', fontWeight: 600,
    color: simpleStatusColor(label), backgroundColor: label === 'Approved' || label === 'Passed'
      ? 'rgba(16, 185, 129, 0.12)'
      : label === 'Not approved' || label === 'Failed'
        ? 'rgba(239, 68, 68, 0.12)'
        : label === 'Needs attention' || label === 'Evaluation incomplete'
          ? 'rgba(245, 158, 11, 0.12)'
          : 'rgba(148, 163, 184, 0.12)',
    whiteSpace: 'nowrap',
  }}>{label}</span>
);

export default function EvaluationReportView({ report, datasetName, generationComplete = false }: EvaluationReportViewProps) {
  const simple = buildSimplifiedReport(report);
  const rawReport = report.evaluation_report || report.report || report;
  const overview = simple.overview;
  const findings = simple.findings;
  const name = datasetName || rawReport.provenance?.dataset_name || 'Synthetic dataset';
  const generated = generationComplete || String(rawReport.generation_status || '').toLowerCase() === 'completed'
    || rawReport.artifact_available === true
    || overview.syntheticRows != null;
  const promptNote = simple.isPromptSeed
    ? 'This assessment uses an AI generated seed as its reference. It describes consistency with that seed and does not confirm real world usefulness.'
    : '';
  const evaluationMode = rawReport.evaluation_mode || rawReport.provenance?.evaluation_mode;
  const protocolNote = evaluationMode === 'strict_validation'
    ? 'A held-out portion of the uploaded reference data stayed separate during generation and was used for evaluation.'
    : evaluationMode === 'standard_reference'
      ? 'Results were compared with the uploaded reference data without holding a portion aside before generation.'
      : '';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.9rem' }}>
      <Card>
        <CardContent style={{ padding: '1.15rem 1.25rem' }}>
          <h3 style={{ margin: '0 0 0.85rem', fontSize: '1rem', fontWeight: 600, color: 'var(--text-primary)' }}>Dataset Overview</h3>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(145px, 1fr))', gap: '0.75rem' }}>
            <OverviewItem label="Dataset" value={name} />
            <OverviewItem label="Generated rows" value={overview.syntheticRows == null ? '—' : overview.syntheticRows.toLocaleString()} />
            <OverviewItem label="Columns" value={overview.columns == null ? '—' : overview.columns.toLocaleString()} />
            <OverviewItem label="Generator" value={overview.generator || '—'} />
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardContent style={{ padding: '1.15rem 1.25rem' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.75rem', flexWrap: 'wrap' }}>
            <h3 style={{ margin: 0, fontSize: '1rem', fontWeight: 600, color: 'var(--text-primary)' }}>Dataset Status</h3>
            <StatusPill label={generated ? 'Generated' : 'Not ready'} />
          </div>
          <div style={{ marginTop: '0.7rem', display: 'flex', alignItems: 'center', gap: '0.65rem', flexWrap: 'wrap' }}>
            <strong style={{ color: 'var(--text-primary)', fontSize: '0.9rem' }}>Evaluation</strong>
            <StatusPill label={overview.evaluationStatusLabel} />
          </div>
          <div style={{ marginTop: '0.45rem', display: 'flex', alignItems: 'center', gap: '0.65rem', flexWrap: 'wrap' }}>
            <strong style={{ color: 'var(--text-primary)', fontSize: '0.9rem' }}>Approval</strong>
            <StatusPill label={simple.release.label} />
          </div>
          <p style={{ margin: '0.5rem 0 0', color: 'var(--text-secondary)', fontSize: '0.84rem', lineHeight: 1.5 }}>{simple.release.sentence}</p>
          {promptNote && <p style={{ margin: '0.5rem 0 0', color: 'var(--text-muted)', fontSize: '0.78rem' }}>{promptNote}</p>}
          {protocolNote && <p style={{ margin: '0.5rem 0 0', color: 'var(--text-muted)', fontSize: '0.78rem' }}>{protocolNote}</p>}
        </CardContent>
      </Card>

      {simple.summaryRows.length > 0 && (
        <Card>
          <CardContent style={{ padding: '1.15rem 1.25rem' }}>
            <h3 style={{ margin: '0 0 0.65rem', fontSize: '0.95rem', fontWeight: 600, color: 'var(--text-primary)' }}>Quality Summary</h3>
            <p style={{ margin: '0 0 0.5rem', color: 'var(--text-secondary)', fontSize: '0.8rem' }}>
              Quality requirements define the conditions your synthetic dataset should satisfy before SynthGen marks it as approved.
            </p>
            <div>
              {simple.summaryRows.map((row, index) => (
                <div key={row.key} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.75rem', padding: '0.55rem 0', borderBottom: index < simple.summaryRows.length - 1 ? '1px solid var(--border-subtle)' : 'none' }}>
                  <span style={{ color: 'var(--text-primary)', fontSize: '0.86rem' }}>{row.label}</span>
                  <StatusPill label={row.status} />
                </div>
              ))}
            </div>
            <p style={{ margin: '0.65rem 0 0', color: 'var(--text-muted)', fontSize: '0.75rem' }}>
              Checks run automatically when they apply. Approval covers these requirements only and does not guarantee suitability for every use.
            </p>
            <p style={{ margin: '0.35rem 0 0', color: 'var(--text-muted)', fontSize: '0.75rem' }}>
              Privacy indicators can highlight potential risk; they do not prove anonymity or provide differential privacy.
            </p>
          </CardContent>
        </Card>
      )}

      {findings.length > 0 && (
        <Card>
          <CardContent style={{ padding: '1.05rem 1.25rem' }}>
            <h3 style={{ margin: '0 0 0.5rem', fontSize: '0.92rem', fontWeight: 600, color: 'var(--text-primary)' }}>Important Findings</h3>
            <ul style={{ margin: 0, paddingLeft: '1.15rem', display: 'flex', flexDirection: 'column', gap: '0.4rem', fontSize: '0.82rem', color: 'var(--text-secondary)' }}>
              {findings.map((finding, index) => <li key={index}>{finding}</li>)}
            </ul>
          </CardContent>
        </Card>
      )}
    </div>
  );
}

const OverviewItem: React.FC<{ label: string; value: string }> = ({ label, value }) => (
  <div style={{ padding: '0.7rem 0.85rem', backgroundColor: 'var(--bg-secondary)', borderRadius: 'var(--radius-sm)', minWidth: 0 }}>
    <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)' }}>{label}</div>
    <div style={{ fontSize: '0.95rem', fontWeight: 600, color: 'var(--text-primary)', marginTop: '0.2rem', overflowWrap: 'anywhere' }}>{value}</div>
  </div>
);
