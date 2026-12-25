"""Deterministic Train-on-Synthetic / Test-on-Reference utility evaluation.

Supports both:
- Strict validation mode: caller passes pre-split `real_train_data` and
  `real_test_data` created BEFORE generator fitting so holdout rows never
  enter training or preprocessing.
- Standard reference mode: splits `real_data` internally and explicitly flags
  that holdout isolation from generator fitting is NOT guaranteed.
"""

from decimal import Decimal
from typing import Any, Dict, List, Optional


def _incomplete(reason: str, **details) -> Dict[str, Any]:
    return {
        "status": "INCOMPLETE",
        "task": None,
        "target_column": details.pop("target_column", None),
        "metrics": {},
        "errors": [{"component": "ml_utility", "message": reason}],
        "configuration": details,
        "limitations": ["No utility metric is emitted when task definition or data is unsuitable."],
    }


def _class_token(value) -> str:
    import numbers
    import numpy as np

    if isinstance(value, (bool, np.bool_)):
        return f"boolean:{bool(value)}"
    if isinstance(value, numbers.Number):
        return f"numeric:{Decimal(str(value)).normalize()}"
    return f"{type(value).__module__}.{type(value).__qualname__}:{value!r}"


def _prepare_feature_frames(feature_columns, numeric_features, categorical_features, frame):
    import numpy as np
    import pandas as pd

    prepared = frame[feature_columns].copy()
    for column in numeric_features:
        prepared[column] = pd.to_numeric(prepared[column], errors="coerce")
        prepared[column] = prepared[column].replace([np.inf, -np.inf], np.nan)
    for column in categorical_features:
        prepared[column] = prepared[column].map(
            lambda value: np.nan
            if pd.isna(value)
            else f"{type(value).__module__}.{type(value).__qualname__}:{value!r}"
        )
    return prepared


def _build_transformers(numeric_features, categorical_features):
    from sklearn.impute import SimpleImputer
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import OneHotEncoder

    transformers = []
    if numeric_features:
        transformers.append((
            "numeric",
            SimpleImputer(strategy="median", keep_empty_features=True),
            numeric_features,
        ))
    if categorical_features:
        transformers.append((
            "categorical",
            Pipeline([
                ("imputer", SimpleImputer(strategy="constant", fill_value="<MISSING>", keep_empty_features=True)),
                ("onehot", OneHotEncoder(handle_unknown="ignore")),
            ]),
            categorical_features,
        ))
    return transformers


def evaluate_ml_utility(
    real_data,
    synthetic_data,
    *,
    target_column: Optional[str] = None,
    task_type: Optional[str] = None,
    random_seed: int = 42,
    random_seeds: Optional[List[int]] = None,
    test_size: float = 0.2,
    n_estimators: int = 100,
    real_train_data=None,
    real_test_data=None,
    holdout_isolated: bool = False,
    match_training_size: bool = False,
    enabled: bool = True,
) -> Dict[str, Any]:
    """Evaluate TRTR and TSTR on one fixed holdout from reference data.

    When `real_train_data` and `real_test_data` are supplied, they are used
    directly without re-splitting, supporting strict split-before-generator
    validation. Separate preprocessing/model pipelines are fit strictly inside
    each training set, never on the holdout partition.
    """
    import numpy as np
    import pandas as pd
    from sklearn.compose import ColumnTransformer
    from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor
    from sklearn.metrics import (
        accuracy_score,
        average_precision_score,
        f1_score,
        mean_absolute_error,
        mean_squared_error,
        precision_score,
        recall_score,
        r2_score,
        roc_auc_score,
    )
    from sklearn.model_selection import train_test_split
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import LabelEncoder
    from app.tools.schema_evaluator import evaluate_schema_fidelity

    if not enabled:
        return {
            "status": "SKIPPED",
            "task": task_type,
            "target_column": target_column,
            "metrics": {},
            "errors": [],
            "warnings": ["ML utility evaluation was explicitly disabled by configuration."],
            "limitations": ["No predictive utility metrics were computed."],
        }

    if target_column is None:
        return _incomplete(
            "Target column is required; no target was selected automatically.",
            candidate_columns=[str(column) for column in real_data.columns],
            random_seed=random_seed,
            test_size=test_size,
        )
    if task_type not in {"classification", "regression"}:
        return _incomplete(
            "Task type must be explicitly set to 'classification' or 'regression'.",
            target_column=target_column,
            candidate_task_types=["classification", "regression"],
            random_seed=random_seed,
            test_size=test_size,
        )
    if not 0 < test_size < 1:
        raise ValueError("test_size must be between zero and one")

    pre_split = real_train_data is not None and real_test_data is not None
    reference_for_schema = real_train_data if pre_split else real_data

    if target_column not in reference_for_schema.columns or target_column not in synthetic_data.columns:
        return _incomplete(
            "Configured target column must exist in both datasets.",
            target_column=target_column,
            random_seed=random_seed,
            test_size=test_size,
        )
    if pre_split and target_column not in real_test_data.columns:
        return _incomplete(
            "Configured target column must exist in the holdout partition.",
            target_column=target_column,
            random_seed=random_seed,
            test_size=test_size,
        )
    if reference_for_schema.columns.duplicated().any() or synthetic_data.columns.duplicated().any():
        return _incomplete(
            "Duplicate column labels prevent unambiguous target and feature selection.",
            target_column=target_column,
            random_seed=random_seed,
            test_size=test_size,
        )

    feature_columns = [
        column for column in reference_for_schema.columns
        if column != target_column and column in synthetic_data.columns
    ]
    missing_features = [
        column for column in reference_for_schema.columns
        if column != target_column and column not in synthetic_data.columns
    ]
    if missing_features or not feature_columns:
        return _incomplete(
            "Synthetic data must contain all reference feature columns and at least one feature is required.",
            target_column=target_column,
            missing_features=[str(column) for column in missing_features],
            random_seed=random_seed,
            test_size=test_size,
        )
    schema_result = evaluate_schema_fidelity(reference_for_schema, synthetic_data)
    incompatible = [
        check["column"] for check in schema_result["columns"]
        if check.get("type_compatible") is False
    ]
    if incompatible:
        return _incomplete(
            "Configured target/features contain incompatible reference and synthetic type families.",
            target_column=target_column,
            incompatible_columns=incompatible,
            random_seed=random_seed,
            test_size=test_size,
        )

    split_note = ""
    stratified = False
    if pre_split:
        train_frame = real_train_data.loc[real_train_data[target_column].notna()].reset_index(drop=True)
        test_frame = real_test_data.loc[real_test_data[target_column].notna()].reset_index(drop=True)
        split_note = "Pre-split reference training and untouched holdout partitions supplied."
        if len(train_frame) < 2 or len(test_frame) < 1:
            return _incomplete(
                "Pre-split reference partitions require at least two non-null training rows and one holdout row.",
                target_column=target_column,
                task_type=task_type,
                real_train_rows=int(len(train_frame)),
                real_test_rows=int(len(test_frame)),
            )
    else:
        real_target = real_data[target_column]
        real_indices = np.flatnonzero(real_target.notna().to_numpy())
        if len(real_indices) < 5:
            return _incomplete(
                "At least five real target rows and two synthetic target rows are required for this holdout protocol.",
                target_column=target_column,
                real_target_rows=int(len(real_indices)),
                synthetic_target_rows=int(synthetic_data[target_column].notna().sum()),
                random_seed=random_seed,
                test_size=test_size,
            )
        stratification = None
        if task_type == "classification":
            target_tokens = real_target.iloc[real_indices].map(_class_token)
            counts = target_tokens.value_counts()
            proposed_test_count = max(1, int(np.ceil(len(real_indices) * test_size)))
            if len(counts) > 1 and counts.min() >= 2 and proposed_test_count >= len(counts):
                stratification = target_tokens
                stratified = True
            else:
                split_note = "Stratification was not feasible; deterministic unstratified split used."
        try:
            train_positions, test_positions = train_test_split(
                real_indices,
                test_size=test_size,
                random_state=random_seed,
                stratify=stratification,
            )
        except ValueError as exc:
            return _incomplete(
                f"Unable to create the real holdout split: {exc}",
                target_column=target_column,
                task_type=task_type,
                random_seed=random_seed,
                test_size=test_size,
            )
        if len(train_positions) < 2 or len(test_positions) < 1:
            return _incomplete(
                "The resulting real train/test split is too small to fit and evaluate a model.",
                target_column=target_column,
                task_type=task_type,
                real_train_rows=int(len(train_positions)),
                real_test_rows=int(len(test_positions)),
                random_seed=random_seed,
                test_size=test_size,
            )
        train_frame = real_data.iloc[train_positions].reset_index(drop=True)
        test_frame = real_data.iloc[test_positions].reset_index(drop=True)

    synth_frame = synthetic_data.loc[synthetic_data[target_column].notna()].reset_index(drop=True)
    if len(synth_frame) < 2:
        return _incomplete(
            "At least five real target rows and two synthetic target rows are required for this holdout protocol.",
            target_column=target_column,
            real_target_rows=int(len(train_frame) + len(test_frame)),
            synthetic_target_rows=int(len(synth_frame)),
            random_seed=random_seed,
            test_size=test_size,
        )

    numeric_features = []
    categorical_features = []
    for column in feature_columns:
        dtype = train_frame[column].dtype
        if pd.api.types.is_numeric_dtype(dtype) and not pd.api.types.is_bool_dtype(dtype):
            numeric_features.append(column)
        else:
            categorical_features.append(column)

    real_train_x = _prepare_feature_frames(feature_columns, numeric_features, categorical_features, train_frame)
    real_test_x = _prepare_feature_frames(feature_columns, numeric_features, categorical_features, test_frame)
    synth_train_x = _prepare_feature_frames(feature_columns, numeric_features, categorical_features, synth_frame)

    target_encoder = None
    unseen_synthetic_target_rows = 0
    if task_type == "classification":
        target_encoder = LabelEncoder()
        real_train_tokens = train_frame[target_column].map(_class_token)
        target_encoder.fit(real_train_tokens)
        train_classes = set(target_encoder.classes_)

        synth_tokens = synth_frame[target_column].map(_class_token)
        known_mask = synth_tokens.isin(train_classes)
        unseen_synthetic_target_rows = int((~known_mask).sum())
        synth_frame = synth_frame.loc[known_mask].reset_index(drop=True)
        synth_train_x = synth_train_x.loc[known_mask].reset_index(drop=True)
        synth_tokens = synth_tokens.loc[known_mask].reset_index(drop=True)
        if len(synth_frame) < 2:
            return _incomplete(
                "Fewer than two synthetic target rows have classes present in the real training partition.",
                target_column=target_column,
                task_type=task_type,
                unseen_synthetic_target_rows=unseen_synthetic_target_rows,
                random_seed=random_seed,
                test_size=test_size,
            )

        test_tokens = test_frame[target_column].map(_class_token)
        test_known = test_tokens.isin(train_classes)
        if not bool(test_known.all()):
            return _incomplete(
                "The real test split contains a class absent from the real training partition.",
                target_column=target_column,
                task_type=task_type,
                unseen_test_classes=sorted(set(test_tokens[~test_known])),
                random_seed=random_seed,
                test_size=test_size,
            )
        y_real_train = target_encoder.transform(real_train_tokens)
        y_real_test = target_encoder.transform(test_tokens)
        y_synthetic_train = target_encoder.transform(synth_tokens)
        class_display = [str(value) for value in target_encoder.classes_]
    else:
        y_real_train_num = pd.to_numeric(train_frame[target_column], errors="coerce")
        y_real_test_num = pd.to_numeric(test_frame[target_column], errors="coerce")
        y_synth_num = pd.to_numeric(synth_frame[target_column], errors="coerce")
        valid_all = (
            bool(np.isfinite(y_real_train_num.to_numpy(dtype=float, na_value=np.nan)).all())
            and bool(np.isfinite(y_real_test_num.to_numpy(dtype=float, na_value=np.nan)).all())
            and bool(np.isfinite(y_synth_num.to_numpy(dtype=float, na_value=np.nan)).all())
        )
        if not valid_all:
            return _incomplete(
                "Regression targets must be finite numeric values; invalid targets were not silently dropped.",
                target_column=target_column,
                task_type=task_type,
                random_seed=random_seed,
                test_size=test_size,
            )
        y_real_train = y_real_train_num.to_numpy(dtype=float)
        y_real_test = y_real_test_num.to_numpy(dtype=float)
        y_synthetic_train = y_synth_num.to_numpy(dtype=float)
        class_display = None

    # Optional equal-training-size subsampling for fair TRTR vs TSTR comparison
    size_matched = False
    if match_training_size and len(synth_train_x) > len(real_train_x):
        rng = np.random.default_rng(int(random_seed))
        keep = np.sort(rng.choice(len(synth_train_x), size=len(real_train_x), replace=False))
        synth_train_x = synth_train_x.iloc[keep].reset_index(drop=True)
        y_synthetic_train = y_synthetic_train[keep]
        size_matched = True

    seeds_to_run = list(random_seeds) if random_seeds else [int(random_seed)]
    model_class = RandomForestClassifier if task_type == "classification" else RandomForestRegressor

    def run_single_seed(seed: int):
        model_params = {"n_estimators": int(n_estimators), "random_state": int(seed), "n_jobs": 1}

        def fit_predict(tx, ty):
            pipeline = Pipeline([
                ("preprocess", ColumnTransformer(_build_transformers(numeric_features, categorical_features), remainder="drop")),
                ("model", model_class(**model_params)),
            ])
            pipeline.fit(tx, ty)
            pred = pipeline.predict(real_test_x)
            proba = pipeline.predict_proba(real_test_x) if task_type == "classification" else None
            return pipeline, pred, proba

        real_model, real_pred, real_proba = fit_predict(real_train_x, y_real_train)
        synth_model, synth_pred, synth_proba = fit_predict(synth_train_x, y_synthetic_train)

        if task_type == "classification":
            labels = np.arange(len(target_encoder.classes_))

            def cls_metrics(pred):
                matrix = np.zeros((len(labels), len(labels)), dtype=int)
                for actual, predicted in zip(y_real_test, pred):
                    matrix[int(actual), int(predicted)] += 1
                return {
                    "accuracy": float(accuracy_score(y_real_test, pred)),
                    "precision_weighted": float(precision_score(y_real_test, pred, average="weighted", labels=labels, zero_division=0)),
                    "recall_weighted": float(recall_score(y_real_test, pred, average="weighted", labels=labels, zero_division=0)),
                    "f1_weighted": float(f1_score(y_real_test, pred, average="weighted", labels=labels, zero_division=0)),
                    "confusion_matrix": matrix.tolist(),
                }

            def auc_metric(model, proba):
                if len(np.unique(y_real_test)) < 2:
                    return {"value": None, "status": "UNAVAILABLE", "reason": "The real test partition contains fewer than two classes."}
                if len(model.classes_) != len(labels) or not np.array_equal(model.classes_, labels):
                    return {"value": None, "status": "UNAVAILABLE", "reason": "The training partition did not contain the full real class set needed for comparable probabilities."}
                try:
                    if len(labels) == 2:
                        val = roc_auc_score(y_real_test, proba[:, 1])
                    else:
                        val = roc_auc_score(y_real_test, proba, labels=labels, multi_class="ovr", average="weighted")
                    return {"value": float(val), "status": "COMPLETED", "reason": None}
                except ValueError as exc:
                    return {"value": None, "status": "UNAVAILABLE", "reason": str(exc)}

            def pr_auc_metric(model, proba):
                if len(labels) != 2:
                    return {"value": None, "status": "UNAVAILABLE", "reason": "PR-AUC is computed for binary classification only."}
                if len(np.unique(y_real_test)) < 2:
                    return {"value": None, "status": "UNAVAILABLE", "reason": "The real test partition contains fewer than two classes."}
                if len(model.classes_) != 2 or not np.array_equal(model.classes_, labels):
                    return {"value": None, "status": "UNAVAILABLE", "reason": "The training partition did not contain both binary classes."}
                try:
                    val = average_precision_score(y_real_test, proba[:, 1])
                    return {"value": float(val), "status": "COMPLETED", "reason": None}
                except ValueError as exc:
                    return {"value": None, "status": "UNAVAILABLE", "reason": str(exc)}

            return {
                "TRTR": cls_metrics(real_pred),
                "TSTR": cls_metrics(synth_pred),
                "roc_auc": {
                    "TRTR": auc_metric(real_model, real_proba),
                    "TSTR": auc_metric(synth_model, synth_proba),
                },
                "pr_auc": {
                    "TRTR": pr_auc_metric(real_model, real_proba),
                    "TSTR": pr_auc_metric(synth_model, synth_proba),
                },
            }

        def reg_metrics(pred):
            target_variance = float(np.var(y_real_test))
            r2 = float(r2_score(y_real_test, pred, force_finite=False)) if target_variance > 0 else None
            return {
                "mae": float(mean_absolute_error(y_real_test, pred)),
                "rmse": float(np.sqrt(mean_squared_error(y_real_test, pred))),
                "r2": r2,
                "r2_status": "COMPLETED" if r2 is not None and np.isfinite(r2) else "UNAVAILABLE",
                "r2_reason": None if r2 is not None and np.isfinite(r2) else "R² is undefined for a constant real test target.",
            }

        return {
            "TRTR": reg_metrics(real_pred),
            "TSTR": reg_metrics(synth_pred),
        }

    try:
        seed_runs = [run_single_seed(s) for s in seeds_to_run]
    except Exception as exc:
        return _incomplete(
            f"Model fitting or prediction failed: {type(exc).__name__}: {exc}",
            target_column=target_column,
            task_type=task_type,
            model="RandomForest",
            random_seed=random_seed,
            test_size=test_size,
        )

    metrics = seed_runs[0]
    multi_seed_summary = None
    if len(seeds_to_run) > 1:
        def agg(values):
            arr = [float(v) for v in values if v is not None and np.isfinite(v)]
            if not arr:
                return {"mean": None, "std": None, "count": 0}
            return {
                "mean": float(np.mean(arr)),
                "std": float(np.std(arr, ddof=1)) if len(arr) > 1 else 0.0,
                "count": len(arr),
            }

        if task_type == "classification":
            multi_seed_summary = {
                split: {
                    m: agg([r[split][m] for r in seed_runs])
                    for m in ("accuracy", "precision_weighted", "recall_weighted", "f1_weighted")
                }
                for split in ("TRTR", "TSTR")
            }
        else:
            multi_seed_summary = {
                split: {
                    m: agg([r[split][m] for r in seed_runs])
                    for m in ("mae", "rmse", "r2")
                }
                for split in ("TRTR", "TSTR")
            }

    class_distribution = None
    if task_type == "classification":
        class_distribution = {
            "real_training": {str(v): int(c) for v, c in train_frame[target_column].map(str).value_counts().items()},
            "synthetic_training": {str(v): int(c) for v, c in synth_frame[target_column].map(str).value_counts().items()},
            "test": {str(v): int(c) for v, c in test_frame[target_column].map(str).value_counts().items()},
            "class_labels_fit_from_real_training_only": class_display,
        }

    effective_holdout_isolated = bool(holdout_isolated and pre_split)
    warnings: List[str] = []
    if not effective_holdout_isolated:
        warnings.append(
            "Holdout isolation from generator fitting was NOT established. Treat TSTR as a standard reference "
            "comparison rather than a leakage-free generalization experiment."
        )
    if unseen_synthetic_target_rows > 0:
        warnings.append(
            f"Excluded {unseen_synthetic_target_rows} synthetic row(s) whose target class was absent from real training data."
        )
    if len(train_frame) != len(synth_train_x):
        warnings.append(
            f"Training set sizes differ (reference={len(train_frame)}, synthetic={len(synth_train_x)}); "
            "size differences can affect model performance independently of data quality."
        )

    return {
        "status": "COMPLETED",
        "task": task_type,
        "target_column": target_column,
        "feature_columns": [str(column) for column in feature_columns],
        "ignored_synthetic_columns": [
            str(column) for column in synthetic_data.columns if column not in reference_for_schema.columns
        ],
        "metrics": metrics,
        "multi_seed_summary": multi_seed_summary,
        "holdout_isolated": effective_holdout_isolated,
        "evaluation_mode": "strict_validation" if effective_holdout_isolated else "standard_reference",
        "dataset_sizes": {
            "real_rows": int(len(train_frame) + len(test_frame)),
            "real_training_rows": int(len(train_frame)),
            "real_test_rows": int(len(test_frame)),
            "synthetic_rows": int(len(synthetic_data)),
            "synthetic_training_rows": int(len(synth_train_x)),
            "synthetic_rows_with_unseen_target_class": unseen_synthetic_target_rows,
            "training_size_matched": size_matched,
        },
        "class_distribution": class_distribution,
        "warnings": warnings,
        "configuration": {
            "model": "RandomForestClassifier" if task_type == "classification" else "RandomForestRegressor",
            "model_parameters": {
                "n_estimators": int(n_estimators),
                "random_state": int(seeds_to_run[0]),
                "n_jobs": 1,
            },
            "random_seeds": [int(s) for s in seeds_to_run],
            "test_size": float(test_size),
            "random_seed": int(random_seed),
            "split_stratified": stratified,
            "pre_split_supplied": pre_split,
            "split_note": split_note,
            "preprocessing": {
                "numeric": "median imputation fit within each training pipeline; all-empty columns retained",
                "categorical": "typed string tokens, constant missing imputation, one-hot encoding with unknown categories ignored",
                "fit_policy": "TRTR preprocessing fits only on real training rows; TSTR preprocessing fits only on synthetic training rows",
            },
        },
        "limitations": [
            "TSTR measures utility only for this selected target, model family, split, and dataset; it is not a universal synthetic data score or privacy guarantee.",
            "Random forests are a baseline model family and may not generalize to other downstream learners.",
            "TRTR is a reference baseline on the same holdout, not a theoretical upper bound.",
            "ROC-AUC is computed when the holdout contains at least two classes and the fitted model covers all real training classes; PR-AUC is computed for binary classification under the same conditions.",
            "Synthetic training rows whose target class is absent from the real training partition are excluded and counted.",
        ],
    }
