from langchain_core.messages import SystemMessage, HumanMessage
from app.core.llm_provider import LLMProvider
from app.prompts.evaluation import EVALUATION_SYSTEM_PROMPT, EVALUATION_USER_PROMPT
from app.schemas.evaluation import EvaluationReport
from app.core.logging import logger
import json

# Evaluation detail context limits (chars)
EVALUATION_DETAIL_LIMIT = 2000


class EvaluationAgent:
    def __init__(self):
        self.llm = LLMProvider.get_llm(temperature=0.2)

    def summarize_evaluation(self, report: EvaluationReport) -> str:
        logger.info("EvaluationAgent summarizing deterministic v2 report...")

        def _dump_limited(payload: dict) -> str:
            text = json.dumps(payload or {}, indent=2)
            if len(text) > EVALUATION_DETAIL_LIMIT:
                return text[:EVALUATION_DETAIL_LIMIT] + "\n... [truncated]"
            return text

        summary_fallback = (
            f"Evaluation status: {report.evaluation_status.value}. "
            f"Acceptance status: {report.acceptance_status.value}. "
            f"Mode: {report.evaluation_mode}. "
            f"Components: {report.component_statuses}."
        )

        messages = [
            SystemMessage(content=EVALUATION_SYSTEM_PROMPT),
            HumanMessage(content=EVALUATION_USER_PROMPT.format(
                evaluation_status=report.evaluation_status.value,
                acceptance_status=report.acceptance_status.value,
                evaluation_mode=report.evaluation_mode,
                component_statuses=json.dumps(report.component_statuses),
                acceptance_decision=_dump_limited(report.acceptance_decision),
                statistical_details=_dump_limited(report.statistical_details),
                privacy_details=_dump_limited(report.privacy_details),
                ml_utility_details=_dump_limited(report.ml_utility_details),
            )),
        ]

        try:
            result = self.llm.invoke(messages)
            return result.content
        except Exception as e:
            logger.error(f"Failed to summarize evaluation with LLM: {e}")
            return summary_fallback
