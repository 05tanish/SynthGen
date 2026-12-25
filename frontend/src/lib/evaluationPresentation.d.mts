export function metricText(value: unknown): string;
export function qualityDecisionText(
  evaluationStatus?: string | null,
  accepted?: boolean | null,
  acceptanceStatus?: string | null,
): string;
export function evaluationModeLabel(mode?: string | null): string;
export function evidenceCategoryLabel(category?: string | null): string;
export function releaseStatusMeta(
  releaseStatus?: string | null,
  policyConfigured?: boolean | null,
): {
  label: string;
  color: string;
  bg: string;
  canAutoDownload: boolean;
  isBlocked: boolean;
};
export function shortHash(value?: string | null, length?: number): string;
export function componentStatusColor(status?: string | null): string;
export function buildCorrelationChartData(
  statisticalDetails?: Record<string, any>,
  limit?: number,
): Array<{ pair: string; reference: number; synthetic: number; method: string; absDiff: number }>;
export function buildMlComparisonChartData(
  mlDetails?: Record<string, any>,
): Array<{ metric: string; reference: number; synthetic: number }>;
export function simpleStatusColor(label: string): string;
export function buildSimplifiedReport(report?: Record<string, any>): {
  overview: {
    syntheticRows: number | null;
    columns: number | null;
    generator: string | null;
    evaluationStatus: string;
    evaluationStatusLabel: string;
  };
  release: { label: string; sentence: string };
  summaryRows: Array<{ key: string; label: string; status: string }>;
  privacy: { status: string; summary: string; limitation: string };
  mlUtility: {
    status: string;
    summary: string;
    isPromptSeed: boolean;
    hasMetrics: boolean;
    metricName: string;
    trtr: number | null;
    tstr: number | null;
    targetColumn: string | null;
    task: string | null;
    note: string;
  };
  benchmark: {
    status: string;
    rawStatus: string;
    name: string;
    metricName: string;
    hasMetrics: boolean;
    trtr: number | null;
    tstr: number | null;
    summary: string;
  } | null;
  findings: string[];
  isPromptSeed: boolean;
};
export function evaluationSummary(report?: Record<string, any>): {
  available: boolean;
  legacy?: boolean;
  items: Array<{ label: string; value: string; detail: string }>;
};
