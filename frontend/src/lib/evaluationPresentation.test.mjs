import test from 'node:test';
import assert from 'node:assert/strict';

import {
  buildCorrelationChartData,
  buildMlComparisonChartData,
  buildSimplifiedReport,
  evaluationModeLabel,
  evidenceCategoryLabel,
  evaluationSummary,
  metricText,
  qualityDecisionText,
  shortHash,
  simpleStatusColor,
} from './evaluationPresentation.mjs';

test('zero remains a measured zero and missing values remain unavailable', () => {
  assert.equal(metricText(0), '0');
  assert.equal(metricText(null), 'Unavailable');
  assert.equal(metricText(undefined), 'Unavailable');
});

test('failed and incomplete evaluations cannot appear accepted', () => {
  assert.equal(qualityDecisionText('FAILED', true), 'Not evaluated (failed)');
  assert.equal(qualityDecisionText('INCOMPLETE', true), 'Incomplete');
  assert.equal(qualityDecisionText('COMPLETED', null), 'No decision');
});

test('completed decisions preserve explicit true and false states', () => {
  assert.equal(qualityDecisionText('COMPLETED', true), 'Accepted');
  assert.equal(qualityDecisionText('COMPLETED', false), 'Not accepted');
});

test('empty legacy report has no fabricated summary metrics', () => {
  const summary = evaluationSummary({ evaluation_status: 'UNKNOWN' });
  assert.equal(summary.available, false);
  assert.equal(summary.items.length, 4);
  assert.ok(summary.items.every((item) => item.value === 'Unavailable'));
});

test('summary preserves measured zeroes and raw TSTR versus TRTR metrics', () => {
  const summary = evaluationSummary({
    evaluation_status: 'COMPLETED',
    schema_details: { valid: true, issues: [] },
    statistical_details: { columns: { balance: { status: 'COMPLETED' } } },
    privacy_details: { metrics: { exact_match: { synthetic_rows_with_real_match: 0 } } },
    ml_utility_details: {
      status: 'COMPLETED',
      task: 'classification',
      metrics: { TRTR: { f1_weighted: 0.8 }, TSTR: { f1_weighted: 0 } },
    },
  });
  assert.equal(summary.available, true);
  assert.equal(summary.items[0].value, 'Valid');
  assert.equal(summary.items[1].value, '1 / 1 columns');
  assert.equal(summary.items[2].value, '0');
  assert.equal(summary.items[3].value, '0 / 0.8');
});

test('historical scores are shown only when actually stored', () => {
  const summary = evaluationSummary({ report: {
    statistical_score: 0,
    privacy_score: 0.72,
    ml_utility_score: null,
    overall_score: 0.4,
  } });
  assert.equal(summary.available, true);
  assert.equal(summary.legacy, true);
  assert.deepEqual(summary.items.map(({ label, value }) => [label, value]), [
    ['Statistical score', '0'],
    ['Privacy score', '0.72'],
    ['Overall score', '0.4'],
  ]);
});

test('v2 presentation helpers handle acceptance status, modes, hashes, and charts', () => {
  assert.equal(qualityDecisionText('COMPLETED', false, 'REJECTED'), 'Not accepted');
  assert.equal(qualityDecisionText('COMPLETED', null, 'UNDETERMINED'), 'Undetermined');
  assert.equal(evaluationModeLabel('strict_validation'), 'Strict validation (split before training)');
  assert.equal(evaluationModeLabel('prompt_seed'), 'Prompt seed (LLM-generated reference, pre-split)');
  assert.equal(evidenceCategoryLabel('B_PROMPT_SEED_STRICT'), 'B · LLM prompt seed (strict holdout, not real-world)');
  assert.equal(shortHash('abcdef1234567890', 8), 'abcdef12…');

  const corr = buildCorrelationChartData({
    relationships: [
      { status: 'COMPLETED', columns: ['a', 'b'], real_value: 0.9, synthetic_value: 0.2, absolute_difference: 0.7, method: 'pearson_correlation' },
    ],
  });
  assert.equal(corr.length, 1);
  assert.equal(corr[0].pair, 'a vs b');

  const ml = buildMlComparisonChartData({
    status: 'COMPLETED',
    task: 'classification',
    metrics: {
      TRTR: { accuracy: 0.9, precision_weighted: 0.9, recall_weighted: 0.9, f1_weighted: 0.9 },
      TSTR: { accuracy: 0.8, precision_weighted: 0.8, recall_weighted: 0.8, f1_weighted: 0.8 },
      pr_auc: {
        TRTR: { status: 'COMPLETED', value: 0.92 },
        TSTR: { status: 'COMPLETED', value: 0.81 },
      },
    },
  });
  assert.equal(ml.some((row) => row.metric === 'PR-AUC'), true);
});

test('simplified report maps release states and no-policy sentence accurately', () => {
  const noPolicy = buildSimplifiedReport({
    evaluation_status: 'COMPLETED',
    acceptance_decision: { policy_configured: false },
    schema_details: { status: 'COMPLETED', valid: true, issues: [], synthetic_row_count: 500, synthetic_column_count: 8 },
  });
  assert.equal(noPolicy.release.label, 'Pending / Undetermined');
  assert.equal(
    noPolicy.release.sentence,
    'No acceptance policy is configured. This dataset is available for inspection but has not been quality-approved.',
  );
  assert.equal(noPolicy.overview.syntheticRows, 500);
  assert.equal(noPolicy.overview.columns, 8);
  assert.equal(noPolicy.overview.evaluationStatusLabel, 'Completed');

  const approved = buildSimplifiedReport({
    evaluation_status: 'COMPLETED',
    release_status: 'APPROVED_FOR_RELEASE',
    acceptance_status: 'ACCEPTED',
    acceptance_decision: { policy_configured: true },
  });
  assert.equal(approved.release.label, 'Approved');
  assert.equal(simpleStatusColor(approved.release.label), 'var(--success-color)');

  const rejected = buildSimplifiedReport({
    evaluation_status: 'COMPLETED',
    release_status: 'BLOCKED_REJECTED',
    acceptance_status: 'REJECTED',
    acceptance_decision: { policy_configured: true, reasons: ['Privacy threshold exceeded.'] },
  });
  assert.equal(rejected.release.label, 'Not approved');
  assert.equal(rejected.release.sentence, 'Privacy threshold exceeded.');
  assert.equal(simpleStatusColor(rejected.release.label), 'var(--error-color)');

  const pendingPolicy = buildSimplifiedReport({
    evaluation_status: 'INCOMPLETE',
    release_status: 'BLOCKED_UNDETERMINED',
    acceptance_status: 'UNDETERMINED',
    acceptance_decision: { policy_configured: true },
  });
  assert.equal(pendingPolicy.release.label, 'Pending / Undetermined');
  assert.equal(simpleStatusColor(pendingPolicy.release.label), 'var(--warning-color)');
});

test('simplified report never marks incomplete, empty, or skipped checks as Passed', () => {
  const res = buildSimplifiedReport({
    evaluation_status: 'INCOMPLETE',
    schema_details: { status: 'INCOMPLETE' },
    data_quality_details: { status: 'SKIPPED' },
    statistical_details: { status: 'COMPLETED', columns: {}, relationships: [{ status: 'SKIPPED' }] },
    privacy_details: { status: 'NOT_EVALUATED' },
    ml_utility_details: { status: 'NOT_EVALUATED' },
    robustness_details: { status: 'COMPLETED', metrics: { total_constraints_checked: 0, failed_constraints: 0 } },
  });
  assert.ok(res.summaryRows.every((row) => row.status === 'Not evaluated'));
  assert.equal(
    res.mlUtility.summary,
    'ML Utility not evaluated. Select a target column to measure predictive utility.',
  );
  assert.ok(res.findings.includes('ML Utility was not evaluated because no target column was selected.'));
});

test('simplified report surfaces prompt-seed caveats, privacy risks, constraints, and benchmark status cleanly', () => {
  const res = buildSimplifiedReport({
    evaluation_status: 'COMPLETED',
    evaluation_mode: 'prompt_seed',
    strict_split_failed: true,
    prompt_schema_conflicts: ['Column missing_col not found'],
    execution_metadata: {
      generator: { actual_generator: 'GaussianCopula' },
      synthetic_dimensions: { rows: 1000, columns: 6 },
    },
    schema_details: { status: 'COMPLETED', valid: true, issues: [] },
    data_quality_details: { status: 'COMPLETED', warnings: [] },
    statistical_details: {
      status: 'COMPLETED',
      columns: { age: { status: 'COMPLETED' } },
      relationships: [{ status: 'COMPLETED', absolute_difference: 0.1 }],
    },
    privacy_details: {
      status: 'COMPLETED',
      metrics: {
        exact_match: { synthetic_rows_with_real_match: 3, synthetic_row_match_rate: 0.03 },
        rare_record_exposure: { rare_reference_records_matched_exactly: 1 },
      },
    },
    ml_utility_details: {
      status: 'COMPLETED',
      task: 'classification',
      target_column: 'churn',
      reference_source: 'llm_generated_seed',
      metrics: { TRTR: { f1_weighted: 0.85 }, TSTR: { f1_weighted: 0.55 } },
    },
    robustness_details: {
      status: 'COMPLETED',
      metrics: { total_constraints_checked: 4, failed_constraints: 1 },
    },
    benchmark_evaluation_details: {
      status: 'NOT_EVALUATED',
      reason: 'Schema incompatible.',
      benchmark_provenance: { dataset_name: 'UCI Adult' },
    },
  });

  assert.equal(res.isPromptSeed, true);
  assert.equal(res.overview.generator, 'GaussianCopula');
  assert.equal(res.summaryRows.find((r) => r.key === 'schema')?.status, 'Passed');
  assert.equal(res.summaryRows.find((r) => r.key === 'relationships')?.status, 'Passed');
  assert.equal(res.summaryRows.find((r) => r.key === 'privacy')?.status, 'Warning');
  assert.equal(res.summaryRows.find((r) => r.key === 'ml_utility')?.status, 'Warning');
  assert.equal(res.summaryRows.find((r) => r.key === 'constraints')?.status, 'Warning');
  assert.match(res.privacy.summary, /3 exact matches/);
  assert.match(res.privacy.limitation, /not formal anonymity or differential privacy/i);
  assert.match(res.mlUtility.note, /Seed-based evaluation/i);
  assert.equal(res.benchmark?.status, 'Not evaluated');
  assert.equal(res.benchmark?.name, 'UCI Adult');
  assert.equal(new Set(res.findings).size, res.findings.length);
  assert.ok(res.findings.length <= 6);
});

test('simplified report handles completed zero ML utility without treating zero as missing', () => {
  const res = buildSimplifiedReport({
    evaluation_status: 'COMPLETED',
    ml_utility_details: {
      status: 'COMPLETED',
      task: 'regression',
      target_column: 'price',
      metrics: { TRTR: { r2: 0.7 }, TSTR: { r2: 0 } },
    },
  });
  assert.equal(res.mlUtility.hasMetrics, true);
  assert.equal(res.mlUtility.trtr, 0.7);
  assert.equal(res.mlUtility.tstr, 0);
  assert.equal(res.mlUtility.status, 'Warning');
});
