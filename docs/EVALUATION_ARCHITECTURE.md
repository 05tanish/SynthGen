# SynthGen evaluation architecture (v2)

## End-to-end flow

```mermaid
flowchart LR
  API[Upload / prompt API] --> PROV[Provenance & schema fingerprint]
  PROV --> DB[(Dataset JSON metadata)]
  API --> JOB[Generation job]
  JOB --> WORKER[Graph worker]
  WORKER --> GRAPH[LangGraph]
  GRAPH --> SPLIT[prepare_evaluation_split_node]
  SPLIT --> PLAN[plan_generation_node]
  PLAN --> GEN[generate_data_node]
  GEN --> ART[Exact evaluated CSV artifact + SHA-256]
  ART --> EVAL[evaluate_data_node]
  EVAL --> SCHEMA[schema_fidelity]
  EVAL --> DQ[data_quality]
  EVAL --> STAT[statistical_fidelity]
  EVAL --> PRIV[privacy_risk]
  EVAL --> ML[ml_utility]
  EVAL --> ROB[robustness_constraints]
  EVAL --> EVID[evidently_drift internal]
  SCHEMA --> POLICY[AcceptancePolicy]
  DQ --> POLICY
  STAT --> POLICY
  PRIV --> POLICY
  ML --> POLICY
  ROB --> POLICY
  POLICY --> REPORT[Structured EvaluationReport v2]
  REPORT --> ROUTE{should_optimize}
  ROUTE -->|COMPLETED + REJECTED + budget| OPT[optimize_plan_node]
  OPT --> GEN
  ROUTE -->|end| ATOMIC[Atomic DB commit: status + artifact + report]
  ATOMIC --> API2[Job API]
  API2 --> UI[EvaluationReportView + Recharts]
```

## Key design guarantees

1. **Leakage prevention (`strict_validation` vs `standard_reference`):** In `strict_validation` mode, `prepare_evaluation_split_node` splits reference data into training and untouched holdout partitions **before** any generator fitting or preprocessing runs. The generator fits exclusively on `train_data_path`. `holdout_data_path` is never read by `generate_data_node`.
2. **Exact artifact integrity:** Row-count alignment occurs inside `generate_data_node` **before** saving and evaluating `synthetic_data_path`. `graph_worker.py` uploads the exact evaluated bytes (no post-evaluation resampling or deduplication) and records the SHA-256 digest.
3. **Independent component envelopes:** Every customer-facing component (`schema_fidelity`, `data_quality`, `statistical_fidelity`, `privacy_risk`, `ml_utility`, `robustness_constraints`) runs independently and returns a `ComponentResult` with `status`, `metrics`, `interpretation`, `warnings`, `errors`, `limitations`, `execution_time_seconds`, `configuration`, and `metadata`. One component failing does not discard successful independent results.
4. **Separate state axes:**
   - `generation_status` — job execution lifecycle (`pending`, `running`, `completed`, `failed`, `cancelled`).
   - `evaluation_status` — evaluation execution (`PENDING`, `RUNNING`, `COMPLETED`, `INCOMPLETE`, `FAILED`, `SKIPPED`, or legacy `UNKNOWN`).
   - `acceptance_status` — explicit policy outcome (`ACCEPTED`, `REJECTED`, `UNDETERMINED`).
5. **No universal composite score:** Dimensions remain separate. Acceptance uses explicit, configurable, use-case-aware `AcceptancePolicy` rules (`none`, `schema_conformance`, `general`, `privacy_sensitive`, `ml_development`, `custom`).
6. **Reliable optimization loop:** `should_optimize` triggers only when `evaluation_status == COMPLETED`, `acceptance_status == REJECTED`, and `iteration < max_iterations`. Duplicate plan signatures and disabled slow models terminate cleanly. Every iteration is recorded in `iteration_history`, and `best_iteration` is chosen using a deterministic lexicographic objective.
7. **Atomic persistence & cancellation:** `graph_worker.py` checks cancellation before running and before publishing, cleans up pre-split temp files in `finally`, and commits `status`, `synthetic_file_path`, and `evaluation_report_json` atomically in a single transaction.

## Module map

| Component | Module |
|---|---|
| Schemas & contracts | `backend/app/schemas/evaluation.py` |
| Provenance, identity guards & strict split | `backend/app/tools/provenance.py` |
| Public benchmark registry & safe fetch | `backend/app/tools/benchmark_registry.py` |
| Acceptance policy & ranking | `backend/app/tools/acceptance_policy.py` |
| Schema fidelity | `backend/app/tools/schema_evaluator.py` |
| Data quality | `backend/app/tools/data_quality_evaluator.py` |
| Statistical fidelity | `backend/app/tools/statistical_evaluator.py` |
| Privacy risk indicators | `backend/app/tools/privacy_checker.py` |
| ML utility (TRTR/TSTR) | `backend/app/tools/ml_utility_evaluator.py` |
| Robustness & constraints | `backend/app/tools/robustness_evaluator.py` |
| Internal drift diagnostics | `backend/app/tools/evidently_evaluator.py` |
| Graph orchestration | `backend/app/graph/{state,nodes,routers,workflow}.py` |
| Worker persistence | `backend/app/workers/graph_worker.py` |
| Frontend report & charts | `frontend/src/components/evaluation/EvaluationReportView.tsx` |
| Frontend formatters | `frontend/src/lib/evaluationPresentation.mjs` |

## API and database compatibility

Zero database migrations are required. Provenance and evaluation configuration live inside `datasets.schema_json` (`provenance`, `evaluation_config`). Full v2 reports live inside `jobs.evaluation_report_json`. Legacy scalar fields (`statistical_score`, `privacy_score`, `ml_utility_score`, `overall_score`, `passed`) remain nullable for backward compatibility and are never fabricated. Internal `evidently_drift` diagnostics are stripped from customer-facing job API responses.
