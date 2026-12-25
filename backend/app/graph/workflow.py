from langgraph.graph import StateGraph, END
from app.graph.state import GraphState
from app.graph.nodes import (
    prepare_evaluation_split_node,
    plan_generation_node,
    generate_data_node,
    evaluate_data_node,
    optimize_plan_node,
)
from app.graph.routers import should_optimize


def build_workflow() -> StateGraph:
    """Builds the LangGraph workflow for synthetic data generation and evaluation."""
    workflow = StateGraph(GraphState)

    # Add Nodes
    workflow.add_node("prepare_split", prepare_evaluation_split_node)
    workflow.add_node("planner", plan_generation_node)
    workflow.add_node("generator", generate_data_node)
    workflow.add_node("evaluator", evaluate_data_node)
    workflow.add_node("optimizer", optimize_plan_node)

    # Split BEFORE generator training when strict_validation mode is active.
    workflow.set_entry_point("prepare_split")
    workflow.add_edge("prepare_split", "planner")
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

    # Optimizer loops back to generator (keeps the SAME isolated train/holdout split)
    workflow.add_edge("optimizer", "generator")

    return workflow.compile()
