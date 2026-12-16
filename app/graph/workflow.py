import time
from datetime import datetime, timezone

from langgraph.graph import END, StateGraph
from langgraph.errors import GraphInterrupt

from app.graph.checkpointer import create_checkpointer
from app.graph.edges import (
    route_after_human_approval,
    route_after_human_revision,
    route_after_input,
    route_after_output_guardrail,
    route_after_review,
)
from app.graph.nodes import (
    human_approval,
    human_revision_docs,
    input_guardrail,
    output_guardrail,
    read_and_analyze,
    review_docs,
    rewrite_docs,
    save_docs,
    write_docs,
)
from app.graph.state import DocumentationState
from app.execution_store import ExecutionStore
from app.config.settings import WORKSPACE_ROOT


def _state_summary(state):
    keys = (
        "processing_status",
        "rewrite_count",
        "approval_status",
        "source_integrity_status",
        "guardrail_errors",
        "review_result",
        "revision_error",
        "provider",
        "model_name",
        "output_paths",
    )
    summary = {}
    for key in keys:
        if key in state:
            value = state[key]
            if key == "current_file":
                from pathlib import Path
                summary[key] = Path(str(value)).name
            elif key in {"guardrail_errors", "review_result", "output_paths"}:
                summary[key] = value
            else:
                summary[key] = value
    return summary


def _traced_node(store, node_name, node_function, max_attempts=3):
    def traced(state, config):
        configurable = (config or {}).get("configurable", {})
        file_id = configurable.get("thread_id")
        conversation_id = configurable.get("conversion_id") or file_id
        started_at = datetime.now(timezone.utc).isoformat()
        start = time.monotonic()
        last_error = None
        last_trace = None

        for attempt in range(max_attempts):
            attempt_started = datetime.now(timezone.utc).isoformat()
            try:
                if attempt:
                    store.add_event(
                        file_id or "", conversation_id or "", node_name,
                        attempt, "Retrying", started_at=attempt_started,
                        retry_attempt=attempt, event_type="retry",
                    )
                result = node_function(state)
                completed_at = datetime.now(timezone.utc).isoformat()
                duration_ms = int((time.monotonic() - start) * 1000)
                if file_id:
                    store.update_file_status(file_id, "Running", _state_summary(result), node_name)
                    store.add_event(
                        file_id,
                        conversation_id or "",
                        node_name,
                        attempt + 1,
                        "Completed",
                        started_at=started_at,
                        completed_at=completed_at,
                        duration_ms=duration_ms,
                        input_summary=_state_summary(state),
                        output_summary=_state_summary(result),
                        retry_attempt=attempt,
                        checkpoint=node_name,
                        event_type="node",
                    )
                return result
            except GraphInterrupt:
                if file_id and node_name == "human_approval":
                    approval_cycle_id = __import__("uuid").uuid4().hex
                    now = datetime.now(timezone.utc).isoformat()
                    store.update_file_status(
                        file_id,
                        "Awaiting Approval",
                        _state_summary(state),
                        "human_approval",
                    )
                    for status in ("Approval Requested", "Waiting for Approval"):
                        store.add_event(
                            file_id,
                            conversation_id or "",
                            "approval_lifecycle",
                            0,
                            status,
                            started_at=now,
                            checkpoint="human_approval",
                            event_type="lifecycle",
                            action_details={
                                "approval_cycle_id": approval_cycle_id,
                                "request": "choose",
                                "review_required": True,
                            },
                            approval_cycle_id=approval_cycle_id,
                        )
                raise
            except Exception as exc:
                last_error = exc
                last_trace = __import__("traceback").format_exc()
                if attempt + 1 < max_attempts:
                    time.sleep(min(0.25 * (attempt + 1), 1.0))
                    continue

        completed_at = datetime.now(timezone.utc).isoformat()
        duration_ms = int((time.monotonic() - start) * 1000)
        if file_id:
            store.update_file_status(file_id, "Failed", _state_summary(state), node_name)
            store.add_event(
                file_id,
                conversation_id or "",
                node_name,
                max_attempts,
                "Failed",
                started_at=started_at,
                completed_at=completed_at,
                duration_ms=duration_ms,
                input_summary=_state_summary(state),
                error=str(last_error),
                stack_trace=last_trace,
                retry_attempt=max_attempts - 1,
                checkpoint=node_name,
                event_type="node",
            )
        raise last_error

    return traced


def build_workflow():
    graph = StateGraph(DocumentationState)
    store = ExecutionStore(WORKSPACE_ROOT / "checkpoints.sqlite")
    traced = lambda name, function, attempts=3: _traced_node(store, name, function, attempts)
    graph.add_node("input_guardrail", traced("input_guardrail", input_guardrail, 1))
    graph.add_node("read_and_analyze", traced("read_and_analyze", read_and_analyze, 2))
    graph.add_node("write_docs", traced("write_docs", write_docs, 3))
    graph.add_node("output_guardrail", traced("output_guardrail", output_guardrail, 2))
    graph.add_node("review_docs", traced("review_docs", review_docs, 3))
    graph.add_node("rewrite_docs", traced("rewrite_docs", rewrite_docs, 3))
    graph.add_node("human_approval", traced("human_approval", human_approval, 1))
    graph.add_node("human_revision_docs", traced("human_revision_docs", human_revision_docs, 3))
    graph.add_node("save_docs", traced("save_docs", save_docs, 2))
    graph.add_node("end", lambda state: state)

    graph.set_entry_point("input_guardrail")
    graph.add_conditional_edges("input_guardrail", route_after_input, {
        "read_and_analyze": "read_and_analyze",
        "end": "end",
    })
    graph.add_edge("read_and_analyze", "write_docs")
    graph.add_edge("write_docs", "output_guardrail")
    graph.add_conditional_edges("output_guardrail", route_after_output_guardrail, {
        "review_docs": "review_docs",
        "rewrite_docs": "rewrite_docs",
        "end": "end",
    })
    graph.add_conditional_edges("review_docs", route_after_review, {
        "rewrite_docs": "rewrite_docs",
        "human_approval": "human_approval",
    })
    graph.add_edge("rewrite_docs", "output_guardrail")
    graph.add_conditional_edges("human_approval", route_after_human_approval, {
        "save_docs": "save_docs",
        "human_revision_docs": "human_revision_docs",
        "end": "end",
    })
    graph.add_conditional_edges("human_revision_docs", route_after_human_revision, {
        "human_approval": "human_approval",
        "output_guardrail": "output_guardrail",
    })
    graph.add_edge("save_docs", END)
    graph.add_edge("end", END)
    return graph.compile(checkpointer=create_checkpointer())


def print_execution_graph(compiled_workflow) -> str:
    diagram = compiled_workflow.get_graph().draw_ascii()
    print("\nLangGraph execution diagram:\n", flush=True)
    print(diagram, flush=True)
    return diagram
