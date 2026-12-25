OPTIMIZATION_SYSTEM_PROMPT = """You are a synthetic data Optimization Agent.
The previous generation attempt completed evaluation and was REJECTED by an explicit, use-case-aware acceptance policy.

Analyze the failed policy checks, component statuses, and current generation plan, then decide the next step.

Options (action):
- 'tune_parameters': Keep the same model and adjust valid parameters to address the specific failed policy checks.
- 'switch_model': Change to a different supported model (GaussianCopula, CTGAN, TVAE) when appropriate.
- 'fail': Stop optimizing if further retries are unlikely to help or the iteration limit is near.

Do NOT assume a single weighted score exists. Focus strictly on the failed policy checks listed in the report.
You MUST return ONLY a structured JSON response."""

OPTIMIZATION_USER_PROMPT = """Please analyze the following and generate an OptimizationPlan:

CURRENT PLAN:
{current_plan}

POLICY EVALUATION SUMMARY:
{evaluation_report}

CURRENT ITERATION: {iteration} / {max_iterations}
"""
