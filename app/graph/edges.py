from app.config.settings import MAX_REWRITE_ATTEMPTS


def route_after_input(state: dict) -> str:
    return "read_and_analyze" if state.get("processing_status") == "validated" else "end"


def route_after_output_guardrail(state: dict) -> str:
    if state.get("source_integrity_status") == "passed":
        return "review_docs"
    if state.get("rewrite_count", 0) < MAX_REWRITE_ATTEMPTS:
        return "rewrite_docs"
    return "end"


def route_after_review(state: dict) -> str:
    review = state.get("review_result") or {}
    if review.get("passed"):
        return "human_approval"
    if state.get("rewrite_count", 0) < MAX_REWRITE_ATTEMPTS:
        return "rewrite_docs"
    return "human_approval"


def route_after_human_approval(state: dict) -> str:
    status = state.get("approval_status", "pending")
    if status == "approve":
        return "save_docs"
    if status == "revise":
        return "human_revision_docs"
    return "end"


def route_after_human_revision(state: dict) -> str:
    return "human_approval" if state.get("revision_error") else "output_guardrail"
