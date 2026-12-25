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

/** Map raw evaluator status + evidence into a minimal user-facing badge. */
function simpleStatus(status, { hasIssue = false, hasWarning = false } = {}) {
  const s = String(status || '').toUpperCase();
  if (s === 'FAILED') return 'Failed';
  if (s === 'INCOMPLETE' || s === 'NOT_EVALUATED' || s === 'SKIPPED' || s === 'UNKNOWN' || !s) {
    return 'Not evaluated';
  }
  if (hasIssue) return 'Failed';
  if (hasWarning) return 'Warning';
  if (s === 'COMPLETED') return 'Passed';
  return 'Not evaluated';
}

export function simpleStatusColor(label) {
  switch (label) {
    case 'Passed':
    case 'Approved':
      return 'var(--success-color)';
    case 'Failed':
    case 'Not approved':
      return 'var(--error-color)';
    case 'Warning':
    case 'Pending / Undetermined':
      return 'var(--warning-color)';
    default:
      return 'var(--text-muted)';
  }
}

function formatOverallStatusLabel(status) {
  switch (String(status || '').toUpperCase()) {
    case 'COMPLETED':
      return 'Completed';
    case 'INCOMPLETE':
      return 'Incomplete';
    case 'FAILED':
      return 'Failed';
    case 'SKIPPED':
      return 'Skipped';
    default:
      return 'Unavailable';
  }
}

export function buildSimplifiedReport(report = {}) {
  const r = report.evaluation_report || report.report || report;
  const execMeta = r.execution_metadata || {};
  const provenance = r.provenance || {};
  const acceptanceDecision = r.acceptance_decision || {};
  const schema = r.schema_details || {};
  const dq = r.data_quality_details || {};
  const stat = r.statistical_details || {};
  const privacy = r.privacy_details || {};
  const ml = r.ml_utility_details || {};
  const bench = r.benchmark_evaluation_details || {};
  const rob = r.robustness_details || {};
  const isPromptSeed =
    r.evaluation_mode === 'prompt_seed'
    || provenance.origin === 'prompt_seed'
    || ml.reference_source === 'llm_generated_seed';

  // Overview
  const synthRows = execMeta.synthetic_dimensions?.rows ?? schema.synthetic_row_count ?? null;
  const synthCols = execMeta.synthetic_dimensions?.columns ?? schema.synthetic_column_count ?? null;
  const generatorName = execMeta.generator?.actual_generator || execMeta.generator?.requested_generator || null;
  const overallStatus = r.evaluation_status || 'UNKNOWN';
  const overallStatusLabel = formatOverallStatusLabel(overallStatus);

  // Release status (simple 3-state label + single sentence)
  const rel = String(r.release_status || '').toUpperCase();
  const acc = String(r.acceptance_status || '').toUpperCase();
  let releaseLabel = 'Pending / Undetermined';
  let releaseSentence = 'No acceptance policy is configured. This dataset is available for inspection but has not been quality-approved.';
  if (rel === 'APPROVED_FOR_RELEASE' || (overallStatus === 'COMPLETED' && acc === 'ACCEPTED')) {
    releaseLabel = 'Approved';
    releaseSentence = 'All configured quality checks passed and this dataset is approved for use.';
  } else if (rel === 'BLOCKED_REJECTED' || acc === 'REJECTED') {
    releaseLabel = 'Not approved';
    releaseSentence = (acceptanceDecision.reasons && acceptanceDecision.reasons[0])
      || 'One or more required quality policy checks failed.';
  } else if (overallStatus === 'FAILED') {
    releaseLabel = 'Not approved';
    releaseSentence = 'Evaluation could not complete, so this dataset has not been approved.';
  } else if (acceptanceDecision.policy_configured) {
    releaseLabel = 'Pending / Undetermined';
    releaseSentence = 'Some required checks were not completed, so quality approval could not be confirmed.';
  }

  // 1. Schema validation
  const schemaIssues = Array.isArray(schema.issues) ? schema.issues.length : 0;
  const schemaStatus = simpleStatus(schema.status, {
    hasIssue: schema.valid === false || schemaIssues > 0,
  });

  // 2. Data quality
  const dqWarnings = Array.isArray(dq.warnings) ? dq.warnings.length : 0;
  const invalidNumericCount =
    dq.metrics?.invalid_values?.total_invalid_or_non_finite_numeric
    ?? dq.metrics?.invalid_numeric_cells_synthetic
    ?? 0;
  const dqStatus = simpleStatus(dq.status, {
    hasWarning: dqWarnings > 0 || invalidNumericCount > 0,
  });

  // 3. Statistical fidelity
  const statCols = Object.values(stat.columns || {});
  const statIncomplete = statCols.some((c) => c && c.status !== 'COMPLETED');
  const statStatus = !statCols.length
    ? (String(stat.status || '').toUpperCase() === 'FAILED' ? 'Failed' : 'Not evaluated')
    : simpleStatus(stat.status, {
        hasWarning: statIncomplete || (Array.isArray(stat.warnings) && stat.warnings.length > 0),
      });

  // 4. Relationship fidelity
  const rels = Array.isArray(stat.relationships) ? stat.relationships : [];
  const relCompleted = rels.filter((x) => x && x.status === 'COMPLETED');
  const relFailed = rels.some((x) => x && x.status === 'FAILED');
  const relIncomplete = rels.some((x) => x && x.status !== 'COMPLETED');
  const relStatus = !rels.length || !relCompleted.length
    ? (relFailed ? 'Failed' : 'Not evaluated')
    : relCompleted.some((x) => (x.absolute_difference ?? 0) > 0.25) || relIncomplete
      ? 'Warning'
      : 'Passed';

  // 5. Privacy checks
  const exactMatches = privacy.metrics?.exact_match?.synthetic_rows_with_real_match ?? 0;
  const rareMatches = privacy.metrics?.rare_record_exposure?.rare_reference_records_matched_exactly ?? 0;
  const privacyRiskDetected = exactMatches > 0 || rareMatches > 0;
  const privacyStatus = simpleStatus(privacy.status, {
    hasWarning: privacyRiskDetected,
  });
  const privacySummary = privacyStatus === 'Not evaluated'
    ? 'Privacy checks were not evaluated for this run.'
    : privacyStatus === 'Failed'
      ? 'Privacy checks failed to complete.'
      : privacyRiskDetected
        ? `Potential similarity risk detected (${exactMatches} exact match${exactMatches === 1 ? '' : 'es'}${rareMatches > 0 ? `, ${rareMatches} rare record match${rareMatches === 1 ? '' : 'es'}` : ''}).`
        : 'No exact or rare-record matches were detected against the reference data.';

  // 6. ML Utility
  const mlCompleted = ml.status === 'COMPLETED' && ml.metrics;
  const mlMetricKey = ml.task === 'classification' ? 'f1_weighted' : 'r2';
  const mlMetricName = ml.task === 'classification' ? 'F1 score' : 'R²';
  const trtrVal = mlCompleted ? ml.metrics.TRTR?.[mlMetricKey] : null;
  const tstrVal = mlCompleted ? ml.metrics.TSTR?.[mlMetricKey] : null;
  const mlNoTarget = !ml.target_column || ml.reason_code === 'target_column_missing';
  let mlStatus = 'Not evaluated';
  let mlSummary = 'ML Utility not evaluated. Select a target column to measure predictive utility.';
  if (ml.status === 'FAILED') {
    mlStatus = 'Failed';
    mlSummary = ml.reason || 'ML Utility evaluation failed.';
  } else if (mlCompleted && typeof trtrVal === 'number' && typeof tstrVal === 'number') {
    const drop = trtrVal - tstrVal;
    mlStatus = drop > 0.2 ? 'Warning' : 'Passed';
    mlSummary = `Synthetic data ${
      drop <= 0.1
        ? 'closely preserved the target’s predictive pattern.'
        : drop <= 0.2
          ? 'preserved most predictive signal with a moderate gap.'
          : 'showed a noticeable predictive drop compared to the reference baseline.'
    }`;
  } else if (!mlNoTarget && (ml.reason || ml.errors?.[0]?.message)) {
    mlStatus = 'Not evaluated';
    mlSummary = ml.reason || ml.errors[0].message;
  }

  // 7. Constraint validation
  const constraintsChecked = rob.metrics?.total_constraints_checked ?? null;
  const failedConstraints = rob.metrics?.failed_constraints ?? 0;
  const robStatus = constraintsChecked === 0
    ? 'Not evaluated'
    : simpleStatus(rob.status, {
        hasWarning: failedConstraints > 0,
      });

  // Actionable, deduplicated findings only (max 6)
  const findings = [];
  const addFinding = (msg) => {
    const trimmed = String(msg || '').trim();
    if (trimmed && !findings.includes(trimmed)) findings.push(trimmed);
  };
  if (r.strict_split_failed) {
    addFinding('Strict holdout validation could not be performed. Predictive utility was not claimed.');
  }
  if (mlStatus === 'Not evaluated') {
    addFinding(
      mlNoTarget
        ? 'ML Utility was not evaluated because no target column was selected.'
        : mlSummary,
    );
  } else if (mlStatus === 'Failed') {
    addFinding(mlSummary);
  } else if (mlStatus === 'Warning') {
    addFinding('ML Utility showed a noticeable gap between synthetic and reference baselines.');
  }
  if (schemaStatus === 'Failed') {
    addFinding('Schema validation found missing or incompatible columns.');
  }
  if (failedConstraints > 0) {
    addFinding(`Some generated records violate configured constraints (${failedConstraints} check${failedConstraints === 1 ? '' : 's'}).`);
  }
  if (privacyRiskDetected) {
    addFinding('Privacy checks identified potential similarity risks with reference records.');
  } else if (privacyStatus === 'Failed') {
    addFinding('Privacy checks failed to complete.');
  }
  if (isPromptSeed) {
    addFinding('This run used an LLM-generated seed, so evaluation does not validate real-world predictive utility.');
  }
  if (Array.isArray(r.prompt_schema_conflicts) && r.prompt_schema_conflicts.length > 0) {
    addFinding('Your prompt referenced columns not present in the uploaded dataset.');
  }
  if (Object.keys(bench).length > 0 && bench.status === 'NOT_EVALUATED') {
    addFinding(`Independent benchmark not evaluated: ${bench.reason || 'dataset incompatible.'}`);
  }

  return {
    overview: {
      syntheticRows: synthRows,
      columns: synthCols,
      generator: generatorName,
      evaluationStatus: overallStatus,
      evaluationStatusLabel: overallStatusLabel,
    },
    release: {
      label: releaseLabel,
      sentence: releaseSentence,
    },
    summaryRows: [
      { key: 'schema', label: 'Schema validation', status: schemaStatus },
      { key: 'data_quality', label: 'Data quality', status: dqStatus },
      { key: 'statistical', label: 'Statistical fidelity', status: statStatus },
      { key: 'relationships', label: 'Relationship fidelity', status: relStatus },
      { key: 'privacy', label: 'Privacy checks', status: privacyStatus },
      { key: 'ml_utility', label: 'ML Utility', status: mlStatus },
      { key: 'constraints', label: 'Constraint validation', status: robStatus },
    ],
    privacy: {
      status: privacyStatus,
      summary: privacySummary,
      limitation: 'These are empirical similarity checks, not formal anonymity or differential privacy guarantees.',
    },
    mlUtility: {
      status: mlStatus,
      summary: mlSummary,
      isPromptSeed,
      hasMetrics: Boolean(mlCompleted && typeof trtrVal === 'number' && typeof tstrVal === 'number'),
      metricName: mlMetricName,
      trtr: trtrVal,
      tstr: tstrVal,
      targetColumn: ml.target_column || null,
      task: ml.task || null,
      note: isPromptSeed
        ? 'Seed-based evaluation only — measures pattern preservation against an LLM-generated seed, not real-world validation.'
        : 'Compares a model trained on synthetic data against one trained on reference data using the same holdout rows.',
    },
    benchmark: Object.keys(bench).length > 0
      ? {
          status: simpleStatus(bench.status),
          rawStatus: bench.status,
          name: bench.benchmark_provenance?.dataset_name || bench.benchmark_provenance?.benchmark_id || 'Public benchmark',
          metricName: bench.task === 'classification' ? 'F1 score' : 'R²',
          hasMetrics: Boolean(
            bench.status === 'COMPLETED'
            && typeof bench.metrics?.TRTR?.[bench.task === 'classification' ? 'f1_weighted' : 'r2'] === 'number'
            && typeof bench.metrics?.TSTR?.[bench.task === 'classification' ? 'f1_weighted' : 'r2'] === 'number',
          ),
          trtr: bench.metrics?.TRTR?.[bench.task === 'classification' ? 'f1_weighted' : 'r2'] ?? null,
          tstr: bench.metrics?.TSTR?.[bench.task === 'classification' ? 'f1_weighted' : 'r2'] ?? null,
          summary: bench.status === 'COMPLETED'
            ? `TRTR: ${metricText(bench.metrics?.TRTR?.[bench.task === 'classification' ? 'f1_weighted' : 'r2'])} · TSTR: ${metricText(bench.metrics?.TSTR?.[bench.task === 'classification' ? 'f1_weighted' : 'r2'])}`
            : (bench.reason || 'Independent benchmark could not be evaluated.'),
        }
      : null,
    findings: findings.slice(0, 6),
    isPromptSeed,
  };
}
