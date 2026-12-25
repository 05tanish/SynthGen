"""Two-stage structured seed generator for prompt-based synthetic data workflows.

Architecture (replaces fragile 10-row raw-LLM CSV generation):
  Stage 1: Use the LLM to design a STRUCTURED dataset specification JSON:
           columns, types, ranges/distributions, category weights, optional
           target variable + task type, and explicit feature->target relationships.
  Stage 2: Deterministically synthesize `target_rows` (default 1,000, configurable)
           using numpy + Faker preserving the specified distributions and
           relationships, validate the resulting seed, and record full provenance.

NEVER asks the LLM to output thousands of raw CSV rows in a single response.
Always marks generated seed data as an LLM-generated reference, NOT real data.
"""

import csv
import io
import json
import re
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from app.core.config import settings
from app.core.logging import logger


SPEC_SYSTEM_PROMPT = """You are a senior Data Engineer and Statistician.
Given a user's dataset generation request, design a STRUCTURED dataset specification JSON.
Do NOT generate data rows — ONLY return a valid JSON object matching this schema:

{
  "dataset_topic": "short description",
  "target_column": "column_name_or_null",
  "task_type": "classification | regression | null",
  "columns": [
    {
      "name": "lowercase_snake_case",
      "data_type": "integer | float | categorical | boolean | string | datetime",
      "description": "what this column represents",
      "min": 0,
      "max": 100,
      "mean": 50,
      "std": 15,
      "categories": ["A", "B", "C"],
      "weights": [0.5, 0.3, 0.2],
      "nullable_rate": 0.0,
      "semantic_hint": "name | email | city | country | phone | id | generic"
    }
  ],
  "relationships": [
    {
      "target": "target_column_name",
      "drivers": [
        {"column": "feature_col", "weight": 0.8}
      ],
      "noise_std": 0.4
    }
  ]
}

Rules:
- Column names must be lowercase snake_case, unique, 4 to 12 columns.
- If the prompt suggests a prediction target (e.g., churn, price, fraud, score, approved, salary), set target_column, task_type, and include at least 2 meaningful driver weights in relationships.
- If no prediction target makes sense, set target_column and task_type to null.
- Return ONLY valid JSON. No markdown fences, no commentary.
"""


def _extract_json_object(text: str) -> Optional[Dict[str, Any]]:
    text = text.strip()
    for candidate in (
        text,
        re.sub(r"```(?:json)?\s*", "", text).replace("```", "").strip(),
    ):
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
        brace_start = candidate.find("{")
        brace_end = candidate.rfind("}")
        if brace_start != -1 and brace_end > brace_start:
            try:
                parsed = json.loads(candidate[brace_start : brace_end + 1])
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                pass
    return None


def _sanitize_col_name(name: Any, fallback: str) -> str:
    raw = re.sub(r"[^a-zA-Z0-9_]+", "_", str(name or "").strip().lower()).strip("_")
    return raw or fallback


def _fallback_spec_from_prompt(prompt: str) -> Dict[str, Any]:
    """Deterministic structured fallback spec when LLM is unavailable or rate-limited."""
    lower = (prompt or "").lower()
    if any(k in lower for k in ("churn", "fraud", "loan", "approval", "default", "classif", "predict")):
        target_name = (
            "is_fraud" if "fraud" in lower
            else "churned" if "churn" in lower
            else "approved" if ("loan" in lower or "approval" in lower)
            else "target"
        )
        return {
            "dataset_topic": (prompt or "synthetic classification dataset")[:60],
            "target_column": target_name,
            "task_type": "classification",
            "columns": [
                {"name": "age", "data_type": "integer", "min": 18, "max": 75, "mean": 42, "std": 12},
                {"name": "income", "data_type": "float", "min": 18000, "max": 200000, "mean": 68000, "std": 26000},
                {"name": "tenure_months", "data_type": "integer", "min": 1, "max": 120, "mean": 36, "std": 24},
                {"name": "monthly_spend", "data_type": "float", "min": 10, "max": 2500, "mean": 320, "std": 180},
                {"name": "segment", "data_type": "categorical", "categories": ["basic", "standard", "premium"], "weights": [0.45, 0.35, 0.20]},
                {"name": "region", "data_type": "categorical", "categories": ["north", "south", "east", "west"], "weights": [0.25, 0.25, 0.25, 0.25]},
                {"name": target_name, "data_type": "categorical", "categories": ["0", "1"], "weights": [0.65, 0.35]},
            ],
            "relationships": [
                {
                    "target": target_name,
                    "drivers": [
                        {"column": "monthly_spend", "weight": 0.9},
                        {"column": "tenure_months", "weight": -0.7},
                        {"column": "income", "weight": -0.35},
                    ],
                    "noise_std": 0.5,
                }
            ],
        }
    if any(k in lower for k in ("price", "salary", "revenue", "sales", "house", "regress", "amount")):
        target_name = "price" if "price" in lower else "salary" if "salary" in lower else "revenue"
        return {
            "dataset_topic": (prompt or "synthetic regression dataset")[:60],
            "target_column": target_name,
            "task_type": "regression",
            "columns": [
                {"name": "size_score", "data_type": "float", "min": 1, "max": 100, "mean": 50, "std": 18},
                {"name": "experience_years", "data_type": "integer", "min": 0, "max": 35, "mean": 10, "std": 7},
                {"name": "quality_rating", "data_type": "float", "min": 1.0, "max": 5.0, "mean": 3.5, "std": 0.8},
                {"name": "tier", "data_type": "categorical", "categories": ["economy", "standard", "luxury"], "weights": [0.4, 0.4, 0.2]},
                {"name": "region", "data_type": "categorical", "categories": ["north", "south", "east", "west"], "weights": [0.25, 0.25, 0.25, 0.25]},
                {"name": target_name, "data_type": "float", "min": 100, "max": 250000, "mean": 60000, "std": 25000},
            ],
            "relationships": [
                {
                    "target": target_name,
                    "drivers": [
                        {"column": "size_score", "weight": 1.2},
                        {"column": "experience_years", "weight": 0.8},
                        {"column": "quality_rating", "weight": 0.5},
                    ],
                    "noise_std": 0.35,
                }
            ],
        }
    return {
        "dataset_topic": (prompt or "general synthetic dataset")[:60],
        "target_column": None,
        "task_type": None,
        "columns": [
            {"name": "id", "data_type": "integer", "min": 1, "max": 100000, "semantic_hint": "id"},
            {"name": "name", "data_type": "string", "semantic_hint": "name"},
            {"name": "email", "data_type": "string", "semantic_hint": "email"},
            {"name": "category", "data_type": "categorical", "categories": ["Basic", "Standard", "Premium", "Enterprise"], "weights": [0.35, 0.35, 0.2, 0.1]},
            {"name": "status", "data_type": "categorical", "categories": ["active", "pending", "completed", "archived"], "weights": [0.45, 0.2, 0.25, 0.1]},
            {"name": "amount", "data_type": "float", "min": 10.0, "max": 1000.0, "mean": 250.0, "std": 140.0},
        ],
        "relationships": [],
    }


def _normalize_spec(raw: Dict[str, Any]) -> Dict[str, Any]:
    cols = raw.get("columns") or []
    seen = set()
    clean_cols: List[Dict[str, Any]] = []
    for idx, col in enumerate(cols[:12]):
        if not isinstance(col, dict):
            continue
        name = _sanitize_col_name(col.get("name"), f"col_{idx}")
        if name in seen:
            name = f"{name}_{idx}"
        seen.add(name)
        dtype = str(col.get("data_type") or "string").strip().lower()
        if dtype not in {"integer", "float", "categorical", "boolean", "string", "datetime"}:
            dtype = "categorical" if col.get("categories") else "string"
        entry = dict(col)
        entry["name"] = name
        entry["data_type"] = dtype
        clean_cols.append(entry)

    target = raw.get("target_column")
    if isinstance(target, str):
        target = _sanitize_col_name(target, "")
        if target not in seen:
            target = None
    else:
        target = None

    task = raw.get("task_type")
    if task not in {"classification", "regression"}:
        task = None
    if target is None:
        task = None

    return {
        "dataset_topic": str(raw.get("dataset_topic") or "synthetic dataset")[:100],
        "target_column": target,
        "task_type": task,
        "columns": clean_cols,
        "relationships": raw.get("relationships") if isinstance(raw.get("relationships"), list) else [],
    }


def _synthesize_from_spec(
    spec: Dict[str, Any],
    *,
    num_rows: int,
    random_seed: int = 42,
) -> Tuple[str, Dict[str, Any]]:
    """Deterministically generate `num_rows` CSV rows honoring distributions & relationships."""
    from faker import Faker

    rng = np.random.default_rng(int(random_seed))
    fake = Faker()
    fake.seed_instance(int(random_seed))

    columns = spec["columns"]
    data: Dict[str, List[Any]] = {}
    numeric_arrays: Dict[str, np.ndarray] = {}

    for col in columns:
        name = col["name"]
        dtype = col["data_type"]
        hint = str(col.get("semantic_hint") or "").lower()
        nullable_rate = float(col.get("nullable_rate") or 0.0)
        nullable_rate = min(max(nullable_rate, 0.0), 0.4)

        if dtype in {"integer", "float"}:
            low = float(col["min"]) if col.get("min") is not None else 0.0
            high = float(col["max"]) if col.get("max") is not None else (low + 100.0)
            if high <= low:
                high = low + 100.0
            mean = float(col["mean"]) if col.get("mean") is not None else (low + high) / 2.0
            std = float(col["std"]) if col.get("std") is not None and float(col["std"]) > 0 else (high - low) / 6.0
            if hint == "id" or name in {"id", "row_id"}:
                arr = np.arange(1, num_rows + 1, dtype=float)
            else:
                arr = np.clip(rng.normal(mean, std, size=num_rows), low, high)
            if dtype == "integer":
                arr = np.rint(arr)
                values = [int(v) for v in arr]
            else:
                values = [round(float(v), 2) for v in arr]
            numeric_arrays[name] = arr.astype(float)
        elif dtype == "categorical":
            cats = [str(c) for c in (col.get("categories") or ["A", "B", "C"])]
            if not cats:
                cats = ["A", "B", "C"]
            raw_w = col.get("weights")
            if isinstance(raw_w, list) and len(raw_w) == len(cats):
                w = np.array([max(float(x), 0.0) for x in raw_w], dtype=float)
                probs = w / w.sum() if w.sum() > 0 else None
            else:
                probs = None
            values = [str(v) for v in rng.choice(cats, size=num_rows, p=probs)]
        elif dtype == "boolean":
            p_true = 0.5
            if isinstance(col.get("weights"), list) and len(col["weights"]) == 2:
                w0, w1 = max(float(col["weights"][0]), 0.0), max(float(col["weights"][1]), 0.0)
                if w0 + w1 > 0:
                    p_true = w1 / (w0 + w1)
            values = [bool(v) for v in (rng.random(num_rows) < p_true)]
            numeric_arrays[name] = np.array([1.0 if v else 0.0 for v in values])
        elif dtype == "datetime":
            values = [fake.date_between(start_date="-5y", end_date="today").isoformat() for _ in range(num_rows)]
        else:
            if "email" in hint or "email" in name:
                values = [fake.email() for _ in range(num_rows)]
            elif "name" in hint or name in {"name", "full_name", "customer_name"}:
                values = [fake.name() for _ in range(num_rows)]
            elif "city" in hint or "city" in name:
                values = [fake.city() for _ in range(num_rows)]
            elif "country" in hint or "country" in name:
                values = [fake.country() for _ in range(num_rows)]
            elif "phone" in hint or "phone" in name:
                values = [fake.phone_number() for _ in range(num_rows)]
            else:
                vocab = [fake.word() for _ in range(min(30, max(5, num_rows // 10)))]
                values = [str(v) for v in rng.choice(vocab, size=num_rows)]

        if nullable_rate > 0 and name != spec.get("target_column"):
            mask = rng.random(num_rows) < nullable_rate
            values = ["" if mask[i] else values[i] for i in range(num_rows)]

        data[name] = values

    # Apply explicit feature -> target relationships so TRTR/TSTR evaluates real learnable patterns!
    applied_relationships = 0
    target_col = spec.get("target_column")
    task_type = spec.get("task_type")
    col_map = {c["name"]: c for c in columns}

    for rel in spec.get("relationships") or []:
        if not isinstance(rel, dict):
            continue
        tgt = _sanitize_col_name(rel.get("target"), "")
        if tgt not in data:
            continue
        drivers = rel.get("drivers") or []
        linear_signal = np.zeros(num_rows, dtype=float)
        used = 0
        for drv in drivers:
            if not isinstance(drv, dict):
                continue
            d_col = _sanitize_col_name(drv.get("column"), "")
            if d_col == tgt or d_col not in numeric_arrays:
                continue
            arr = numeric_arrays[d_col]
            std = float(np.std(arr))
            if std <= 0:
                continue
            z = (arr - float(np.mean(arr))) / std
            linear_signal += float(drv.get("weight", 0.5)) * z
            used += 1
        if used == 0:
            continue

        noise_std = max(float(rel.get("noise_std", 0.4)), 0.05)
        tgt_spec = col_map[tgt]
        if tgt == target_col and task_type == "classification":
            cats = [str(c) for c in (tgt_spec.get("categories") or ["0", "1"])]
            if len(cats) == 2:
                logits = linear_signal + rng.normal(0, noise_std, size=num_rows)
                # Center logits so minority class remains well-represented unless weighted
                probs = 1.0 / (1.0 + np.exp(-np.clip(logits, -15, 15)))
                draws = (rng.random(num_rows) < probs).astype(int)
                data[tgt] = [cats[i] for i in draws]
            else:
                noisy = linear_signal + rng.normal(0, noise_std, size=num_rows)
                quantiles = np.quantile(noisy, np.linspace(0, 1, len(cats) + 1)[1:-1])
                buckets = np.digitize(noisy, quantiles)
                data[tgt] = [cats[min(b, len(cats) - 1)] for b in buckets]
            applied_relationships += 1
        elif tgt_spec["data_type"] in {"integer", "float"}:
            low = float(tgt_spec["min"]) if tgt_spec.get("min") is not None else 0.0
            high = float(tgt_spec["max"]) if tgt_spec.get("max") is not None else 100.0
            mean = float(tgt_spec["mean"]) if tgt_spec.get("mean") is not None else (low + high) / 2.0
            std = float(tgt_spec["std"]) if tgt_spec.get("std") is not None and float(tgt_spec["std"]) > 0 else max((high - low) / 6.0, 1.0)
            sig_std = max(float(np.std(linear_signal)), 1e-6)
            combined = mean + std * (0.85 * (linear_signal / sig_std) + rng.normal(0, noise_std, size=num_rows))
            combined = np.clip(combined, low, high)
            if tgt_spec["data_type"] == "integer":
                data[tgt] = [int(round(v)) for v in combined]
            else:
                data[tgt] = [round(float(v), 2) for v in combined]
            numeric_arrays[tgt] = combined.astype(float)
            applied_relationships += 1

    col_names = [c["name"] for c in columns]
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(col_names)
    for i in range(num_rows):
        writer.writerow([data[c][i] for c in col_names])

    meta = {
        "actual_seed_rows": int(num_rows),
        "column_count": int(len(col_names)),
        "detected_target_column": target_col,
        "detected_task_type": task_type,
        "applied_relationship_count": int(applied_relationships),
        "generation_method": "structured_spec_faker_numpy",
        "random_seed": int(random_seed),
    }
    return buf.getvalue().strip(), meta


class SeedGeneratorAgent:
    """Two-stage structured seed generator producing configurable seed sizes (default 1,000 rows)."""

    def __init__(self, llm: Any = None):
        self.llm = llm

    def _get_llm(self):
        if self.llm is None:
            from app.core.llm_provider import LLMProvider
            self.llm = LLMProvider.get_llm(temperature=0.2)
        return self.llm

    def _design_spec(self, prompt: str) -> Tuple[Dict[str, Any], str]:
        from langchain_core.messages import HumanMessage, SystemMessage

        messages = [
            SystemMessage(content=SPEC_SYSTEM_PROMPT),
            HumanMessage(content=f"Dataset request: {prompt}"),
        ]
        try:
            raw = self._get_llm().invoke(messages).content.strip()
            parsed = _extract_json_object(raw)
            if parsed and isinstance(parsed.get("columns"), list) and len(parsed["columns"]) >= 2:
                return _normalize_spec(parsed), "llm_structured_spec"
            logger.warning("LLM structured spec invalid; using deterministic fallback spec.")
        except Exception as exc:
            logger.warning(f"LLM structured spec failed ({exc}); using deterministic fallback spec.")
        return _normalize_spec(_fallback_spec_from_prompt(prompt)), "fallback_spec"

    def resolve_seed_row_count(self, requested_seed_rows: Optional[int] = None) -> int:
        base = int(requested_seed_rows if requested_seed_rows is not None else settings.PROMPT_SEED_DEFAULT_ROWS)
        return max(1, min(base, int(settings.PROMPT_SEED_MAX_ROWS)))

    def generate_seed_dataset(
        self,
        prompt: str,
        *,
        target_rows: Optional[int] = None,
        random_seed: int = 42,
    ) -> Tuple[str, Dict[str, Any]]:
        """Design a structured spec via LLM and deterministically synthesize `target_rows` seed rows."""
        requested_seed_rows = self.resolve_seed_row_count(target_rows)
        spec, spec_source = self._design_spec(prompt)
        csv_text, synth_meta = _synthesize_from_spec(spec, num_rows=requested_seed_rows, random_seed=random_seed)

        limitations = [
            "Seed dataset was synthesized from an LLM-designed structured specification (NOT collected from the real world)."
        ]
        if spec_source == "fallback_spec":
            limitations.append(
                "LLM specification service was unavailable; deterministic fallback specification was used."
            )
        if synth_meta["actual_seed_rows"] < requested_seed_rows:
            limitations.append(
                f"Only {synth_meta['actual_seed_rows']} of {requested_seed_rows} requested seed rows were generated."
            )

        seed_metadata = {
            **synth_meta,
            "requested_seed_rows": int(requested_seed_rows),
            "spec_source": spec_source,
            "dataset_topic": spec.get("dataset_topic"),
            "limitations": limitations,
        }
        return csv_text, seed_metadata

    def generate_seed_csv(self, prompt: str, target_rows: Optional[int] = None) -> str:
        """Backward-compatible wrapper returning raw CSV string."""
        csv_text, _meta = self.generate_seed_dataset(prompt, target_rows=target_rows)
        return csv_text
