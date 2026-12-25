# SynthGen evaluation methodology (v2)

This document defines the exact evaluation protocol implemented in SynthGen v2. It reports empirical properties of the provided reference and synthetic tables; it does not certify a generator, guarantee anonymity, or fabricate a universal quality score.

## Provenance & Evaluation Modes

Because SynthGen cannot verify whether an uploaded dataset represents authentic real-world observations, uploaded data is labeled by **dataset role** (`reference`, `training`, `validation`, `synthetic`, `benchmark`, `unknown_provenance`) and **provenance declaration**. Every report stores a SHA-256 schema fingerprint, evaluated artifact SHA-256 digest, evaluation run ID, evaluation mode, generator metadata, and package versions.

- **`strict_validation`:** Reference data is split deterministically into training and untouched holdout partitions *before* fitting any generator or preprocessor. Generators fit only on the training partition. Diagnostics compare synthetic output against the training partition, and ML utility evaluates both TRTR and TSTR on the exact same untouched holdout.
- **`standard_reference`:** Compares an already-generated synthetic dataset directly against an uploaded reference dataset. Reports clearly warn that leakage-free ML generalization is **not** guaranteed when generator training history is unknown.

## Independent Evaluation Components

### 1. Schema Fidelity (`schema_evaluator.py`)
Checks row/column counts, missing/unexpected/duplicate columns, broad type-family compatibility (integer/float share numeric; boolean and datetime are distinct; object/string/categorical share categorical), nullability, and missing rates.

### 2. Data Quality (`data_quality_evaluator.py`)
Measures duplicate row counts/rates, cell missingness, row-level co-missingness pattern similarity (`1 - TVD` over null signatures), invalid/non-finite numeric values, constant/all-null degenerate columns, and rare-category preservation (reference categories with count `<= 5` or proportion `<= 5%`).

### 3. Statistical Fidelity (`statistical_evaluator.py`)
- **Numeric:** mean, sample std (`ddof=1`), median, quantiles (1st, 25th, 50th, 75th, 99th), missing-rate delta, non-finite counts, and Wasserstein-1 distance (in original feature units).
- **Datetime:** UTC min/max, median difference (days), and Wasserstein-1 distance (days).
- **Categorical:** total variation distance (`TVD = 0.5 * sum |P(k) - Q(k)|` in `[0, 1]`), unseen synthetic category counts/examples, rare-category preservation rate, and typed value keys (so `1` and `"1"` are never conflated).
- **Relationships:** pairwise Pearson correlation (numeric/numeric), uncorrected Cramér's V (categorical/categorical, capped at 100,000 contingency cells), and correlation ratio `eta^2` (categorical/numeric).

No Kolmogorov–Smirnov p-value is used as a similarity score.

### 4. Privacy-Risk Indicators (`privacy_checker.py`)
**Important:** These are *empirical disclosure-risk indicators*, **not** formal privacy guarantees. No differential privacy or k-anonymity is implemented. BLAKE2b digests are used strictly as canonical exact-equality keys, **not** as anonymization.

- **Exact matches:** duplicate-aware counts of synthetic rows matching a reference row verbatim, reference rows matched, unique matching record values, total matching pairs, and duplicate counts.
- **Rare-record exposure:** counts of unique/rare reference records (frequency `<= rare_record_max_count`, default 1) reproduced verbatim in synthetic output.
- **Complete-record nearest-neighbor Gower distance:** For every `(synthetic_row i, reference_row j)` pair in a chunk, feature distances are averaged across all valid features **for that same pair** before taking `min_j`. Numeric/datetime differences are divided by the reference-sample range and capped at 1 (0/1 for zero-range constant columns); categorical/boolean mismatches are 0/1; missing-value agreement is 0 for both missing and 1 for one-sided missing. Reports full quantiles, mean/std, a 10-bin histogram over `[0, 1]`, and a **reference-to-reference leave-one-out baseline** for context.
- **Attribute disclosure indicator (optional):** When `quasi_identifiers` and `sensitive_attributes` are explicitly configured, computes the empirical accuracy of predicting reference sensitive values from the modal synthetic value sharing the same quasi-identifier tuple, compared against the reference majority baseline. Marked `SKIPPED` when not configured.

### 5. ML Utility (`ml_utility_evaluator.py`)
Requires explicit `target_column` and `task_type` (`classification` or `regression`). Returns `SKIPPED` if explicitly disabled, or `INCOMPLETE` if unconfigured/unsuitable.

- Fits separate preprocessing pipelines (median imputation for numerics; typed token + constant missing imputation + one-hot encoding with `handle_unknown="ignore"` for categoricals) strictly inside each training partition.
- Evaluates TRTR and TSTR on the **exact same** untouched holdout rows.
- **Classification:** accuracy, weighted precision, weighted recall, weighted F1, confusion matrix, ROC-AUC (when holdout has `>= 2` classes and model covers all real training classes), and **PR-AUC** (binary classification under the same conditions).
- **Regression:** MAE, RMSE, and unclipped `R^2` (unavailable for constant test targets).
- **Multi-seed & fairness:** Accepts `random_seeds` list to report mean, std, and completed seed count; optional `match_training_size` subsamples synthetic training rows to match reference training size.

### 6. Robustness & Constraints (`robustness_evaluator.py`)
Checks non-null rules, numeric range bounds, categorical allowed-value domains, and explicit uniqueness constraints. When explicit rules are absent, bounds are derived empirically from the reference table and explicitly flagged as `reference_derived`.

## Acceptance Policy & Optimization

No weighted universal score is computed. An explicit `AcceptancePolicy` (`none`, `schema_conformance`, `general`, `privacy_sensitive`, `ml_development`, `custom`) evaluates each criterion as `PASS`, `FAIL`, `UNDETERMINED`, or `SKIPPED`:
- `FAILED` or `INCOMPLETE` evaluations can **never** be marked `ACCEPTED`.
- Only `COMPLETED` evaluations that are explicitly `REJECTED` within the remaining iteration budget trigger optimization.
- Best-iteration selection uses a deterministic lexicographic tuple: acceptance status → passed checks → fewer failed checks → lower exact-match rate → fewer schema issues → fewer constraint violations → smaller TRTR–TSTR gap.

## Reproducing Checks

```bash
cd backend
./venv/bin/python -m pytest -v tests
```

Frontend checks:

```bash
cd frontend
npm test
npm run build
```

Note on SDV generator benchmarks: the local venv `torch` installation currently cannot load `libtorch_cpu.dylib`, blocking `sdv` imports. See `docs/BENCHMARK_RESULTS.md` for the actual recorded failure.
