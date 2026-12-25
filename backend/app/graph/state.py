from typing import TypedDict, Dict, Any, List, Optional


class GraphState(TypedDict, total=False):
    """
    Represents the state of our synthetic data generation pipeline graph.
    All fields must be JSON-serializable (no raw DataFrames).
    DataFrames are stored on disk and referenced by path.
    """
    # Inputs
    dataset_id: int
    requirement: Optional[str]
    requirement_analysis: Optional[Dict[str, Any]]

    # File paths (serializable)
    real_data_path: str  # Absolute path to the uploaded reference CSV/file on disk
    train_data_path: Optional[str]  # Pre-split training partition (strict_validation only)
    validation_data_path: Optional[str]  # Pre-split validation partition (3-way strict benchmark split)
    holdout_data_path: Optional[str]  # Untouched holdout partition (strict_validation only)

    # Immutable dataset/job identity & provenance
    reference_dataset_id: Optional[Any]
    synthetic_dataset_id: Optional[Any]
    generation_job_id: Optional[Any]
    reference_sha256: Optional[str]
    provenance_metadata: Optional[Dict[str, Any]]
    split_metadata: Optional[Dict[str, Any]]
    holdout_isolated: bool
    evaluation_mode: str
    evaluation_run_id: Optional[str]

    # Metadata
    schema_json: Optional[Dict[str, Any]]
    profile_json: Optional[Dict[str, Any]]
    relationships_json: Optional[Dict[str, Any]]
    evaluation_config: Optional[Dict[str, Any]]
    generator_metadata: Optional[Dict[str, Any]]

    # Plans
    generation_plan: Optional[Dict[str, Any]]
    attempted_plan_signatures: List[str]

    # Outputs (paths, not DataFrames)
    synthetic_data_path: Optional[str]  # Absolute path to exact evaluated temp synthetic CSV
    artifact_sha256: Optional[str]

    # Evaluation
    evaluation_report: Optional[Dict[str, Any]]
    evaluation_summary: Optional[str]
    evaluation_status: Optional[str]
    acceptance_status: Optional[str]
    quality_accepted: Optional[bool]
    evaluation_component: Optional[str]

    # Optimization history & Best Tracking
    iteration_history: List[Dict[str, Any]]
    best_iteration: Optional[int]
    best_synthetic_data_path: Optional[str]
    best_evaluation_report: Optional[Dict[str, Any]]
    best_evaluation_summary: Optional[str]

    # Control Flow
    iteration: int
    max_iterations: int
    is_successful: bool
    status_message: str
