from pathlib import Path

from langgraph.types import interrupt

from app.agents.documentation_agent import (
    DocumentationGenerationError,
    generate_documentation,
)
from app.agents.revision_agent import revise_documentation
from app.agents.reviewer_agent import review_documentation
from app.config.settings import MAX_REWRITE_ATTEMPTS
from app.guardrails.input_guardrail import validate_input
from app.guardrails.output_guardrail import validate_output
from app.tools.code_analyzer import analyze_python_source
from app.tools.call_graph import build_mermaid_call_graph
from app.tools.save_file import save_file


def input_guardrail(state: dict) -> dict:
    files = state.get("uploaded_files", [])
    if not files:
        return {"processing_status": "blocked", "guardrail_errors": ["No files were uploaded."]}
    current = state.get("current_file") or files[0]
    safe, errors, _ = validate_input(current)
    if not safe:
        return {
            "current_file": current,
            "processing_status": "blocked",
            "guardrail_errors": errors,
            "execution_logs": [*state.get("execution_logs", []), f"BLOCKED {Path(current).name}: {errors}"],
        }
    return {
        "current_file": current,
        "processing_status": "validated",
        "guardrail_errors": [],
        "execution_logs": [*state.get("execution_logs", []), f"VALIDATED {Path(current).name}"],
    }


def read_and_analyze(state: dict) -> dict:
    current = state["current_file"]
    safe, _, source = validate_input(current)
    if not safe:
        return {"processing_status": "blocked", "guardrail_errors": ["Input could not be read safely."]}
    analysis = analyze_python_source(source, Path(current).name)
    graph = build_mermaid_call_graph(analysis)
    return {
        "original_source": source,
        "file_analysis": analysis,
        "function_metadata": analysis["functions"] + [
            method for cls in analysis["classes"] for method in cls["methods"]
        ],
        "function_call_graph": graph,
        "processing_status": "analyzed",
        "execution_logs": [*state.get("execution_logs", []), f"ANALYZED {len(analysis['functions'])} functions"],
    }


def write_docs(state: dict) -> dict:
    documented, readme, graph = generate_documentation(
        state["original_source"],
        state["file_analysis"],
        state.get("provider", "groq"),
        state.get("model_name"),
    )
    return {
        "documented_source": documented,
        "readme_content": readme,
        "function_call_graph": graph,
        "processing_status": "docs_generated",
        "rewrite_count": state.get("rewrite_count", 0),
        "execution_logs": [*state.get("execution_logs", []), "GENERATED DOCUMENTATION"],
    }


def output_guardrail(state: dict) -> dict:
    valid, errors, safe_source = validate_output(
        state["original_source"], state["documented_source"]
    )
    status = "passed" if valid else "failed"
    return {
        "documented_source": safe_source,
        "source_integrity_status": status,
        "guardrail_errors": errors,
        "processing_status": "guardrail_failed" if not valid else "guardrail_passed",
        "execution_logs": [*state.get("execution_logs", []),
                           "OUTPUT GUARDRAIL PASSED" if valid else "OUTPUT GUARDRAIL FAILED"],
    }


def review_docs(state: dict) -> dict:
    review = review_documentation(
        state["original_source"], state["documented_source"], state["file_analysis"]
    )
    return {
        "review_result": review.model_dump(),
        "review_feedback": review.feedback,
        "processing_status": "reviewed",
        "execution_logs": [*state.get("execution_logs", []),
                           f"REVIEW {'PASSED' if review.passed else 'FAILED'}"],
    }


def rewrite_docs(state: dict) -> dict:
    count = state.get("rewrite_count", 0) + 1
    if count > MAX_REWRITE_ATTEMPTS:
        count = MAX_REWRITE_ATTEMPTS
    feedback_parts = [
        *state.get("review_feedback", []),
        *state.get("guardrail_errors", []),
    ]
    if state.get("human_feedback"):
        feedback_parts.append(state["human_feedback"])
    feedback = "\n".join(feedback_parts)
    source = (
        state["original_source"]
        if state.get("source_integrity_status") == "failed"
        else state["documented_source"]
    )
    analysis = state["file_analysis"]
    history = [*state.get("revision_history", [])]
    try:
        documented, readme, graph = revise_documentation(
            source, analysis, feedback, state.get("provider", "groq"), state.get("model_name")
        )
    except DocumentationGenerationError as exc:
        history.append({
            "rewrite_count": count,
            "feedback": feedback,
            "status": "failed",
            "error": str(exc),
        })
        return {
            "rewrite_count": count,
            "revision_history": history,
            "revision_error": str(exc),
            "processing_status": "revision_failed",
            "execution_logs": [
                *state.get("execution_logs", []),
                f"REVISION {count} FAILED: {exc}",
            ],
        }

    history.append({
        "rewrite_count": count,
        "feedback": feedback,
        "status": "completed",
    })
    return {
        "documented_source": documented,
        "readme_content": readme,
        "function_call_graph": graph,
        "rewrite_count": count,
        "revision_history": history,
        "revision_error": "",
        "processing_status": "rewritten",
        "execution_logs": [*state.get("execution_logs", []), f"REWRITE {count}"],
    }


def human_revision_docs(state: dict) -> dict:
    human_feedback = state.get("human_feedback", "").strip()
    feedback = "\n".join(
        state.get("review_feedback", []) + ([human_feedback] if human_feedback else [])
    )
    history = [*state.get("human_feedback_history", [])]
    entry = {"feedback": human_feedback, "status": "pending"}
    try:
        documented, readme, graph = revise_documentation(
            state["documented_source"],
            state["file_analysis"],
            feedback,
            state.get("provider", "groq"),
            state.get("model_name"),
        )
    except DocumentationGenerationError as exc:
        entry.update({"status": "failed", "error": str(exc)})
        return {
            "human_feedback_history": [*history, entry],
            "revision_error": str(exc),
            "processing_status": "revision_failed",
            "execution_logs": [
                *state.get("execution_logs", []),
                f"HUMAN REVISION FAILED: {exc}",
            ],
        }

    entry["status"] = "completed"
    return {
        "documented_source": documented,
        "readme_content": readme,
        "function_call_graph": graph,
        "human_feedback_history": [*history, entry],
        "revision_error": "",
        "processing_status": "rewritten",
        "execution_logs": [*state.get("execution_logs", []), "HUMAN REVISION COMPLETED"],
    }


def human_approval(state: dict) -> dict:
    decision = interrupt({
        "action": "choose",
        "file": state["current_file"],
        "review": state.get("review_result"),
        "rewrite_count": state.get("rewrite_count", 0),
        "documented_source": state.get("documented_source"),
        "readme_content": state.get("readme_content"),
        "function_call_graph": state.get("function_call_graph"),
        "warning": "Automatic rewrite attempts exhausted." if state.get("rewrite_count", 0) >= MAX_REWRITE_ATTEMPTS else None,
    })
    if isinstance(decision, dict):
        action = decision.get("action", "reject")
        feedback = decision.get("feedback", "")
    else:
        action = str(decision)
        feedback = ""
    return {
        "approval_status": action,
        "human_feedback": feedback,
        "processing_status": "approved" if action == "approve" else "revision_requested" if action == "revise" else "rejected",
        "execution_logs": [*state.get("execution_logs", []), f"HUMAN {action.upper()}"],
    }


def save_docs(state: dict) -> dict:
    source_path = Path(state["current_file"])
    stem = source_path.stem
    documented_path = save_file(f"documented_source/{stem}_documented.py", state["documented_source"])
    readme_path = save_file(f"readme/{stem}_README.md", state["readme_content"])
    graph_path = save_file(f"diagrams/{stem}_call_graph.mmd", state["function_call_graph"])
    review_text = str(state.get("review_result") or {})
    report_path = save_file(f"reports/{stem}_review_report.txt", review_text)
    return {
        "output_paths": {
            "documented_source": documented_path,
            "readme": readme_path,
            "call_graph": graph_path,
            "review_report": report_path,
        },
        "processing_status": "saved",
        "execution_logs": [*state.get("execution_logs", []), f"SAVED {stem}"],
    }
