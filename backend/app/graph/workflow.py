from langgraph.graph import StateGraph, END
from app.graph.state import GraphState
from app.graph.nodes import (
    assess_dataset_node,
    prepare_evaluation_split_node,
    prepare_data_node,
    plan_generation_node,
    generate_data_node,
    evaluate_data_node,
    optimize_plan_node,
)
from app.graph.routers import should_optimize
from app.tools.dataset_qualifier import UNSUITABLE


def _after_assess(state: GraphState) -> str:
    qual = state.get("qualification_result") or {}
    if qual.get("qualification_status") == UNSUITABLE:
        return "end"
    return "continue"


def _after_split(state: GraphState) -> str:
    if state.get("strict_split_failed"):
        return "end"
    return "continue"


def build_workflow() -> StateGraph:
    """Builds the mandatory end-to-end LangGraph workflow.

    Order:
      assess (profile + qualify + compatibility)
        -> prepare_split (strict split BEFORE prep fitting / generator training)
        -> prepare_data (non-destructive copy; fit-on-train-only in strict mode)
        -> planner
        -> generator (compatibility-checked; never touches holdout)
        -> evaluator (strict fail-closed; acceptance + release gate)
        -> optimizer (only when COMPLETED + REJECTED + budget remaining)
    """
    workflow = StateGraph(GraphState)

    workflow.add_node("assess", assess_dataset_node)
    workflow.add_node("prepare_split", prepare_evaluation_split_node)
    workflow.add_node("prepare_data", prepare_data_node)
    workflow.add_node("planner", plan_generation_node)
    workflow.add_node("generator", generate_data_node)
    workflow.add_node("evaluator", evaluate_data_node)
    workflow.add_node("optimizer", optimize_plan_node)

    workflow.set_entry_point("assess")
    workflow.add_conditional_edges(
        "assess",
        _after_assess,
        {"continue": "prepare_split", "end": END},
    )
    workflow.add_conditional_edges(
        "prepare_split",
        _after_split,
        {"continue": "prepare_data", "end": END},
    )
    workflow.add_edge("prepare_data", "planner")
    workflow.add_edge("planner", "generator")
    workflow.add_edge("generator", "evaluator")

    # Conditional routing after evaluation
    workflow.add_conditional_edges(
        "evaluator",
        should_optimize,
        {
            "end": END,
            "optimize": "optimizer",
        },
    )

    # Optimizer loops back to generator (keeps the SAME isolated train/holdout split & prepared copy)
    workflow.add_edge("optimizer", "generator")

    return workflow.compile()
