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
export function evaluationSummary(report?: Record<string, any>): {
  available: boolean;
  legacy?: boolean;
  items: Array<{ label: string; value: string; detail: string }>;
};
