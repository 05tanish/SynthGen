from langchain_core.messages import SystemMessage, HumanMessage
from app.core.llm_provider import LLMProvider
from app.prompts.optimization import OPTIMIZATION_SYSTEM_PROMPT, OPTIMIZATION_USER_PROMPT
from app.schemas.optimization import OptimizationPlan
from app.core.logging import logger
import json

# Context limits for optimization
EVALUATION_REPORT_LIMIT = 3000


def _compact_evaluation_summary(evaluation_report: dict) -> dict:
    """Summarize policy check failures and key component diagnostics cleanly."""
    decision = (evaluation_report or {}).get("acceptance_decision") or {}
    return {
        "evaluation_status": (evaluation_report or {}).get("evaluation_status"),
        "acceptance_status": (evaluation_report or {}).get("acceptance_status"),
        "evaluation_mode": (evaluation_report or {}).get("evaluation_mode"),
        "failed_checks": [
            c for c in (decision.get("checks") or []) if c.get("status") == "FAIL"
        ],
        "component_statuses": (evaluation_report or {}).get("component_statuses") or {},
        "schema_issues": ((evaluation_report or {}).get("schema_details") or {}).get("issues") or [],
        "exact_match_rate": (
            (((evaluation_report or {}).get("privacy_details") or {}).get("metrics") or {})
            .get("exact_match", {})
            .get("synthetic_row_match_rate")
        ),
        "constraint_violations": (
            (((evaluation_report or {}).get("robustness_details") or {}).get("metrics") or {})
            .get("total_violations")
        ),
        "warnings": ((evaluation_report or {}).get("warnings") or [])[:10],
    }


class OptimizationAgent:
    def __init__(self):
        self.llm = LLMProvider.get_structured_llm(schema=OptimizationPlan, temperature=0.2)

    def optimize(self, current_plan: dict, evaluation_report: dict, iteration: int, max_iterations: int = 3) -> OptimizationPlan:
        logger.info(f"OptimizationAgent analyzing rejected candidate on iteration {iteration}...")

        eval_report_str = json.dumps(_compact_evaluation_summary(evaluation_report))
        if len(eval_report_str) > EVALUATION_REPORT_LIMIT:
            eval_report_str = eval_report_str[:EVALUATION_REPORT_LIMIT]

        messages = [
            SystemMessage(content=OPTIMIZATION_SYSTEM_PROMPT),
            HumanMessage(content=OPTIMIZATION_USER_PROMPT.format(
                current_plan=json.dumps(current_plan),
                evaluation_report=eval_report_str,
                iteration=iteration,
                max_iterations=max_iterations,
            )),
        ]

        try:
            result = self.llm.invoke(messages)
            return result
        except Exception as e:
            logger.error(f"Failed to optimize plan: {e}")
            # Never silently switch generators when the LLM fails — stop explicitly.
            return OptimizationPlan(
                action="fail",
                reasoning=f"Optimization stopped explicitly due to agent error: {type(e).__name__}.",
                new_model=str((current_plan or {}).get("selected_model", "GaussianCopula")),
                new_parameters={},
            )
