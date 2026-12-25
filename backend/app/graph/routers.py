from app.graph.state import GraphState
from app.schemas.evaluation import AcceptanceStatus, EvaluationStatus


def should_optimize(state: GraphState) -> str:
    """Routing logic after evaluation.

    Only optimize when:
      1. Evaluation execution strictly COMPLETED (never FAILED/INCOMPLETE/SKIPPED).
      2. Explicit acceptance policy REJECTED the candidate (never ACCEPTED or UNDETERMINED).
      3. Remaining iteration budget exists.
    """
    evaluation_status = state.get("evaluation_status")
    if evaluation_status != EvaluationStatus.COMPLETED.value:
        return "end"

    acceptance_status = state.get("acceptance_status")
    if acceptance_status is not None:
        if acceptance_status != AcceptanceStatus.REJECTED.value:
            return "end"
    else:
        quality_accepted = state.get("quality_accepted")
        if quality_accepted is not False:
            return "end"

    iteration = int(state.get("iteration", 0))
    max_iterations = int(state.get("max_iterations", 3))
    if iteration >= max_iterations:
        return "end"

    return "optimize"
