export function metricText(value) {
  if (value === null || value === undefined) return 'Unavailable';
  if (typeof value === 'number') {
    return Number.isFinite(value) ? String(Number(value.toPrecision(5))) : 'Unavailable';
  }
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (Array.isArray(value)) return value.length ? value.map(String).join(', ') : 'None';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

export function qualityDecisionText(evaluationStatus, accepted, acceptanceStatus = null) {
  if (evaluationStatus === 'FAILED') return 'Not evaluated (failed)';
  if (evaluationStatus === 'INCOMPLETE') return 'Incomplete';
  if (evaluationStatus === 'SKIPPED') return 'Skipped';
  if (evaluationStatus !== 'COMPLETED') return 'Unavailable';
  if (acceptanceStatus === 'ACCEPTED') return 'Accepted';
  if (acceptanceStatus === 'REJECTED') return 'Not accepted';
  if (acceptanceStatus === 'UNDETERMINED') return 'Undetermined';
  if (accepted === null || accepted === undefined) return 'No decision';
  return accepted ? 'Accepted' : 'Not accepted';
}

export function evaluationModeLabel(mode) {
  if (mode === 'strict_validation') return 'Strict validation (split before training)';
  if (mode === 'prompt_seed') return 'Prompt seed (LLM-generated reference, pre-split)';
  if (mode === 'standard_reference') return 'Standard reference comparison';
  return 'Unknown mode';
}

export function evidenceCategoryLabel(category) {
  switch (category) {
    case 'A_UPLOADED_STRICT':
      return 'A · Uploaded reference (strict holdout)';
    case 'B_PROMPT_SEED_STRICT':
      return 'B · LLM prompt seed (strict holdout, not real-world)';
    case 'C_STANDARD_REFERENCE':
      return 'C · Standard reference (no isolated holdout)';
    case 'D_INDEPENDENT_BENCHMARK':
      return 'D · Independent benchmark (strict holdout)';
    default:
      return category || 'Unspecified';
  }
}

export function releaseStatusMeta(releaseStatus, policyConfigured = null) {
  switch (String(releaseStatus || '').toUpperCase()) {
    case 'APPROVED_FOR_RELEASE':
      return {
        label: 'Approved for release',
        color: 'var(--success-color)',
        bg: 'rgba(16, 185, 129, 0.1)',
        canAutoDownload: true,
        isBlocked: false,
      };
    case 'BLOCKED_REJECTED':
      return {
        label: 'Blocked (rejected by policy)',
        color: 'var(--error-color)',
        bg: 'rgba(239, 68, 68, 0.1)',
        canAutoDownload: false,
        isBlocked: true,
      };
    case 'BLOCKED_UNDETERMINED':
      return {
        label: 'Blocked (undetermined / incomplete)',
        color: 'var(--warning-color)',
        bg: 'rgba(245, 158, 11, 0.1)',
        canAutoDownload: false,
        isBlocked: true,
      };
    case 'UNAPPROVED_NO_POLICY':
      return {
        label: 'Unapproved (no policy configured)',
        color: 'var(--warning-color)',
        bg: 'rgba(245, 158, 11, 0.1)',
        canAutoDownload: policyConfigured !== true,
        isBlocked: false,
      };
    case 'NOT_EVALUATED':
      return {
        label: 'Not evaluated',
        color: 'var(--warning-color)',
        bg: 'rgba(245, 158, 11, 0.1)',
        canAutoDownload: policyConfigured !== true,
        isBlocked: policyConfigured === true,
      };
    default:
      return {
        label: 'Not ready',
        color: 'var(--text-muted)',
        bg: 'var(--bg-secondary)',
        canAutoDownload: false,
        isBlocked: false,
      };
  }
}

export function shortHash(value, length = 12) {
  if (!value || typeof value !== 'string') return 'Unavailable';
  return value.length > length ? `${value.slice(0, length)}…` : value;
}

export function componentStatusColor(status) {
  switch (String(status || '').toUpperCase()) {
    case 'COMPLETED':
    case 'PASS':
    case 'ACCEPTED':
    case 'APPROVED_FOR_RELEASE':
      return 'var(--success-color)';
    case 'FAILED':
    case 'FAIL':
    case 'REJECTED':
    case 'BLOCKED_REJECTED':
      return 'var(--error-color)';
    case 'INCOMPLETE':
    case 'UNDETERMINED':
    case 'NOT_EVALUATED':
    case 'WARNING':
    case 'BLOCKED_UNDETERMINED':
    case 'UNAPPROVED_NO_POLICY':
      return 'var(--warning-color)';
    default:
      return 'var(--text-muted)';
  }
}

export function buildCorrelationChartData(statisticalDetails = {}, limit = 8) {
  const rels = Array.isArray(statisticalDetails.relationships) ? statisticalDetails.relationships : [];
  return rels
    .filter((r) => r && r.status === 'COMPLETED' && typeof r.real_value === 'number' && typeof r.synthetic_value === 'number')
    .sort((a, b) => (b.absolute_difference ?? 0) - (a.absolute_difference ?? 0))
    .slice(0, limit)
    .map((r) => ({
      pair: Array.isArray(r.columns) ? r.columns.join(' vs ') : 'pair',
      reference: Number(r.real_value.toFixed(4)),
      synthetic: Number(r.synthetic_value.toFixed(4)),
      method: r.method,
      absDiff: Number((r.absolute_difference ?? 0).toFixed(4)),
    }));
}

export function buildMlComparisonChartData(mlDetails = {}) {
  if (mlDetails.status !== 'COMPLETED' || !mlDetails.metrics) return [];
  const tr = mlDetails.metrics.TRTR || {};
  const ts = mlDetails.metrics.TSTR || {};
  if (mlDetails.task === 'classification') {
    const rows = [
      { metric: 'Accuracy', reference: tr.accuracy, synthetic: ts.accuracy },
      { metric: 'Precision', reference: tr.precision_weighted, synthetic: ts.precision_weighted },
      { metric: 'Recall', reference: tr.recall_weighted, synthetic: ts.recall_weighted },
      { metric: 'F1 (weighted)', reference: tr.f1_weighted, synthetic: ts.f1_weighted },
    ];
    if (mlDetails.metrics.roc_auc?.TRTR?.status === 'COMPLETED' && mlDetails.metrics.roc_auc?.TSTR?.status === 'COMPLETED') {
      rows.push({
        metric: 'ROC-AUC',
        reference: mlDetails.metrics.roc_auc.TRTR.value,
        synthetic: mlDetails.metrics.roc_auc.TSTR.value,
      });
    }
    if (mlDetails.metrics.pr_auc?.TRTR?.status === 'COMPLETED' && mlDetails.metrics.pr_auc?.TSTR?.status === 'COMPLETED') {
      rows.push({
        metric: 'PR-AUC',
        reference: mlDetails.metrics.pr_auc.TRTR.value,
        synthetic: mlDetails.metrics.pr_auc.TSTR.value,
      });
    }
    return rows.filter((r) => typeof r.reference === 'number' && typeof r.synthetic === 'number');
  }
  if (mlDetails.task === 'regression') {
    return [
      { metric: 'MAE', reference: tr.mae, synthetic: ts.mae },
      { metric: 'RMSE', reference: tr.rmse, synthetic: ts.rmse },
      { metric: 'R²', reference: tr.r2, synthetic: ts.r2 },
    ].filter((r) => typeof r.reference === 'number' && typeof r.synthetic === 'number');
  }
  return [];
}

// Compact raw indicators summary — never combined into an opaque universal score.
/** @param {Record<string, any>} report
 * @returns {{available: boolean, legacy: boolean, items: Array<{label: string, value: string, detail: string}>}}
 */
export function evaluationSummary(report = {}) {
  // Some API responses and historical rows wrap the report one level deep.
  report = report.evaluation_report || report.report || report;
  const schema = report.schema_details || {};
  const statistical = report.statistical_details || {};
  const columns = statistical.columns || {};
  const privacy = report.privacy_details || {};
  const exact = privacy.metrics?.exact_match || {};
  const utility = report.ml_utility_details || {};
  const metrics = utility.metrics || {};
  const schemaAvailable = typeof schema.valid === 'boolean';
  const measuredColumns = Object.values(columns).filter((item) =>
    item && ['COMPLETED', 'INCOMPLETE'].includes(item.status)
  ).length;
  const statisticalAvailable = Object.keys(columns).length > 0;
  const privacyAvailable = typeof exact.synthetic_rows_with_real_match === 'number'
    && Number.isFinite(exact.synthetic_rows_with_real_match);
  const isClassification = utility.task === 'classification';
  const utilityMetric = isClassification ? 'f1_weighted' : 'r2';
  const trtrValue = metrics.TRTR?.[utilityMetric];
  const tstrValue = metrics.TSTR?.[utilityMetric];
  const utilityAvailable = utility.status === 'COMPLETED'
    && typeof trtrValue === 'number' && Number.isFinite(trtrValue)
    && typeof tstrValue === 'number' && Number.isFinite(tstrValue);
  const available = schemaAvailable || statisticalAvailable || privacyAvailable || utilityAvailable;

  // Keep compatibility with reports saved by the previous evaluator. These
  // values are shown only when they were actually persisted; they are never
  // recomputed or replaced with defaults.
  const legacyScores = [
    ['Statistical score', report.statistical_score],
    ['Privacy score', report.privacy_score],
    ['ML utility score', report.ml_utility_score],
    ['Overall score', report.overall_score],
  ].filter(([, value]) => typeof value === 'number' && Number.isFinite(value));

  if (!available && legacyScores.length) {
    return {
      available: true,
      legacy: true,
      items: legacyScores.map(([label, value]) => ({
        label,
        value: metricText(value),
        detail: 'Saved by the previous evaluator',
      })),
    };
  }

  return {
    available,
    legacy: false,
    items: [
      {
        label: 'Schema',
        value: schemaAvailable ? (schema.valid ? 'Valid' : 'Issues found') : 'Unavailable',
        detail: schemaAvailable
          ? `${Array.isArray(schema.issues) ? schema.issues.length : 0} reported issues`
          : 'No schema result was recorded',
      },
      {
        label: 'Statistical coverage',
        value: statisticalAvailable ? `${measuredColumns} / ${Object.keys(columns).length} columns` : 'Unavailable',
        detail: statisticalAvailable ? 'Columns with a reported comparison' : 'No column results were recorded',
      },
      {
        label: 'Exact row matches',
        value: privacyAvailable ? String(exact.synthetic_rows_with_real_match) : 'Unavailable',
        detail: privacyAvailable ? 'Synthetic rows matching a reference row; empirical indicator only' : 'No exact-match result was recorded',
      },
      {
        label: utilityAvailable ? `TSTR vs TRTR ${utilityMetric}` : 'ML utility',
        value: utilityAvailable ? `${metricText(tstrValue)} / ${metricText(trtrValue)}` : 'Unavailable',
        detail: utilityAvailable
          ? (isClassification ? 'Synthetic-trained / reference-trained; weighted F1' : 'Synthetic-trained / reference-trained; R²')
          : 'No completed comparable ML result was recorded',
      },
    ],
  };
}
