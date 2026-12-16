import uuid
from pathlib import Path

import pytest

from app.agents.reviewer_agent import review_documentation
from app.agents.documentation_agent import generate_documentation_deterministic
from app.agents.documentation_agent import DocumentationGenerationError
from app.config.settings import MAX_REWRITE_ATTEMPTS
from app.graph import nodes as workflow_nodes
from app.graph.edges import (
    route_after_human_approval,
    route_after_output_guardrail,
    route_after_review,
)
from app.graph.visualization import render_call_graph_svg, render_workflow_svg
from app.tools.code_analyzer import analyze_python_source
from app.graph.workflow import build_workflow, print_execution_graph
from langgraph.types import Command


def test_deterministic_documentation_covers_all_functions():
    source = "def first():\n    return 1\n\ndef second(value):\n    return value\n"
    analysis = analyze_python_source(source, "example.py")
    documented, readme, graph = generate_documentation_deterministic(source, analysis)
    assert "def first()" in documented
    assert "def second(value)" in documented
    assert "### `first()`" in readme
    assert "flowchart TD" in graph


def test_reviewer_passes_complete_documentation():
    source = "def first():\n    return 1\n"
    analysis = analyze_python_source(source, "example.py")
    documented, _, _ = generate_documentation_deterministic(source, analysis)
    review = review_documentation(source, documented, analysis)
    assert review.passed


def test_human_approval_pauses_and_rejection_prevents_save(monkeypatch):
    monkeypatch.setattr(
        workflow_nodes,
        "generate_documentation",
        lambda source, analysis, provider, model_name:
            generate_documentation_deterministic(source, analysis),
    )
    workflow = build_workflow()
    source = "sample_project/sample_one.py"
    config = {"configurable": {"thread_id": "pytest-human-reject"}}
    result = workflow.invoke({
        "uploaded_files": [str(source)],
        "current_file": str(source),
        "rewrite_count": 0,
        "execution_logs": [],
        "revision_history": [],
        "provider": "ollama",
        "model_name": "test",
    }, config)
    assert "__interrupt__" in result
    resumed = workflow.invoke(Command(resume={"action": "reject"}), config)
    assert resumed["processing_status"] == "rejected"
    assert "output_paths" not in resumed


def test_two_files_each_pause_for_their_own_human_approval(monkeypatch):
    monkeypatch.setattr(
        workflow_nodes,
        "generate_documentation",
        lambda source, analysis, provider, model_name:
            generate_documentation_deterministic(source, analysis),
    )
    compiled = build_workflow()
    waiting_files = []
    for filename in ("sample_one.py", "sample_two.py"):
        source = f"sample_project/{filename}"
        config = {
            "configurable": {
                "thread_id": f"pytest-two-file-{uuid.uuid4().hex}",
            }
        }
        result = compiled.invoke({
            "uploaded_files": [source],
            "current_file": source,
            "rewrite_count": 0,
            "execution_logs": [],
            "revision_history": [],
            "provider": "ollama",
            "model_name": "test",
        }, config)
        if result.get("__interrupt__"):
            waiting_files.append(filename)

    assert waiting_files == ["sample_one.py", "sample_two.py"]


def test_execution_graph_is_printed_to_terminal(capsys):
    print_execution_graph(build_workflow())
    output = capsys.readouterr().out
    assert "LangGraph execution diagram" in output
    assert "input_guardrail" in output
    assert "human_approval" in output
    assert "+" in output


def test_workflow_svg_is_an_image_with_the_workflow_nodes():
    svg = render_workflow_svg()
    assert svg.startswith("<svg")
    assert "<path" in svg
    assert "Output guardrail" in svg
    assert "Human approval" in svg
    assert "Apply human feedback" in svg
    assert "Automatic rewrite" in svg
    assert "invalid output retry" in svg
    assert "retry limit reached" in svg


def test_call_graph_svg_uses_static_function_relationships():
    analysis = analyze_python_source(
        "def leaf():\n    return 1\n\ndef root():\n    return leaf()\n",
        "calls.py",
    )
    svg = render_call_graph_svg(analysis)
    assert svg.startswith("<svg")
    assert "root()" in svg
    assert "leaf()" in svg
    assert "marker-end" in svg


def test_human_revisions_are_unlimited_after_automatic_retry_limit(monkeypatch):
    def generate(source, analysis, provider, model_name):
        return generate_documentation_deterministic(source, analysis)

    def revise(source, analysis, feedback, provider, model_name):
        documented, readme, graph = generate_documentation_deterministic(source, analysis)
        readme += f"\n\nHuman revision requested: {feedback}\n"
        return documented, readme, graph

    monkeypatch.setattr(workflow_nodes, "generate_documentation", generate)
    monkeypatch.setattr(workflow_nodes, "revise_documentation", revise)
    monkeypatch.setattr(
        workflow_nodes, "save_file",
        lambda file_path, content: f"output/{file_path}",
    )
    compiled = build_workflow()
    config = {"configurable": {"thread_id": f"pytest-revision-{uuid.uuid4().hex}"}}
    initial = compiled.invoke({
        "uploaded_files": ["sample_project/sample_one.py"],
        "current_file": "sample_project/sample_one.py",
        "rewrite_count": MAX_REWRITE_ATTEMPTS,
        "execution_logs": [],
        "revision_history": [],
        "human_feedback_history": [],
        "provider": "ollama",
        "model_name": "test",
    }, config)
    assert initial.get("__interrupt__")

    revised = compiled.invoke(
        Command(resume={"action": "revise", "feedback": "Add usage details"}),
        config,
    )
    assert revised.get("__interrupt__")
    assert revised["rewrite_count"] == MAX_REWRITE_ATTEMPTS
    assert "Add usage details" in revised["readme_content"]
    assert revised["human_feedback_history"][0] == {
        "feedback": "Add usage details",
        "status": "completed",
    }

    revised_again = compiled.invoke(
        Command(resume={"action": "revise", "feedback": "Include a second example"}),
        config,
    )
    assert revised_again.get("__interrupt__")
    assert revised_again["rewrite_count"] == MAX_REWRITE_ATTEMPTS
    assert [entry["feedback"] for entry in revised_again["human_feedback_history"]] == [
        "Add usage details",
        "Include a second example",
    ]

    saved = compiled.invoke(Command(resume={"action": "approve"}), config)
    assert saved["processing_status"] == "saved"
    assert saved["approval_status"] == "approve"


def test_failed_human_revision_is_reported_and_returns_to_approval(monkeypatch):
    monkeypatch.setattr(
        workflow_nodes, "generate_documentation",
        lambda source, analysis, provider, model_name:
            generate_documentation_deterministic(source, analysis),
    )

    def fail_revision(*args, **kwargs):
        raise DocumentationGenerationError("Ollama is unavailable")

    monkeypatch.setattr(workflow_nodes, "revise_documentation", fail_revision)
    compiled = build_workflow()
    config = {"configurable": {"thread_id": f"pytest-revision-fail-{uuid.uuid4().hex}"}}
    initial = compiled.invoke({
        "uploaded_files": ["sample_project/sample_one.py"],
        "current_file": "sample_project/sample_one.py",
        "rewrite_count": 0,
        "execution_logs": [],
        "revision_history": [],
        "provider": "ollama",
        "model_name": "test",
    }, config)
    failed_revision = compiled.invoke(
        Command(resume={"action": "revise", "feedback": "Add usage details"}),
        config,
    )
    assert failed_revision.get("__interrupt__")
    assert "Ollama is unavailable" in failed_revision["revision_error"]
    assert failed_revision["human_feedback_history"][0] == {
        "feedback": "Add usage details",
        "status": "failed",
        "error": "Ollama is unavailable",
    }


def test_invalid_generated_python_is_rewritten_before_failing(monkeypatch):
    revision_inputs = []

    def generate(source, analysis, provider, model_name):
        return "def broken():\n    value = 'unterminated\n", "", ""

    def revise(source, analysis, feedback, provider, model_name):
        revision_inputs.append((source, feedback))
        return generate_documentation_deterministic(source, analysis)

    monkeypatch.setattr(workflow_nodes, "generate_documentation", generate)
    monkeypatch.setattr(workflow_nodes, "revise_documentation", revise)
    compiled = build_workflow()
    config = {"configurable": {"thread_id": f"pytest-invalid-output-{uuid.uuid4().hex}"}}
    source_path = "sample_project/sample_one.py"
    original_source = Path(source_path).read_text(encoding="utf-8")

    result = compiled.invoke({
        "uploaded_files": [source_path],
        "current_file": source_path,
        "rewrite_count": 0,
        "execution_logs": [],
        "revision_history": [],
        "provider": "ollama",
        "model_name": "test",
    }, config)

    assert result.get("__interrupt__")
    assert result["source_integrity_status"] == "passed"
    assert result["rewrite_count"] == 1
    assert result["revision_history"][0]["status"] == "completed"
    assert revision_inputs[0][0] == original_source
    assert "Generated source is not valid Python" in revision_inputs[0][1]


def test_automatic_retries_stop_at_limit_but_human_feedback_does_not():
    assert route_after_review({
        "review_result": {"passed": False},
        "rewrite_count": MAX_REWRITE_ATTEMPTS,
    }) == "human_approval"
    assert route_after_output_guardrail({
        "source_integrity_status": "failed",
        "rewrite_count": 0,
    }) == "rewrite_docs"
    assert route_after_output_guardrail({
        "source_integrity_status": "failed",
        "rewrite_count": MAX_REWRITE_ATTEMPTS,
    }) == "end"
    assert route_after_output_guardrail({
        "source_integrity_status": "passed",
        "rewrite_count": MAX_REWRITE_ATTEMPTS,
    }) == "review_docs"
    assert route_after_human_approval({
        "approval_status": "revise",
        "rewrite_count": MAX_REWRITE_ATTEMPTS,
    }) == "human_revision_docs"


def test_native_checkpoint_survives_rebuilding_the_workflow(monkeypatch):
    monkeypatch.setattr(
        workflow_nodes,
        "generate_documentation",
        lambda source, analysis, provider, model_name:
            generate_documentation_deterministic(source, analysis),
    )
    thread_id = f"pytest-restart-{uuid.uuid4().hex}"
    config = {"configurable": {"thread_id": thread_id}}
    initial = {
        "uploaded_files": ["sample_project/sample_one.py"],
        "current_file": "sample_project/sample_one.py",
        "rewrite_count": 0,
        "execution_logs": [],
        "revision_history": [],
        "human_feedback_history": [],
        "provider": "ollama",
        "model_name": "test",
    }

    first_workflow = build_workflow()
    waiting = first_workflow.invoke(initial, config)
    assert waiting.get("__interrupt__")

    rebuilt_workflow = build_workflow()
    resumed = rebuilt_workflow.invoke(Command(resume={"action": "approve"}), config)
    assert resumed["processing_status"] == "saved"


def test_execution_trace_separates_approval_cycles_and_ends_at_save(monkeypatch, tmp_path):
    from app.execution_store import ExecutionStore
    import app.graph.checkpointer as checkpointer_module
    import app.graph.workflow as workflow_module

    monkeypatch.setattr(
        workflow_nodes,
        "generate_documentation",
        lambda source, analysis, provider, model_name:
            generate_documentation_deterministic(source, analysis),
    )

    database = tmp_path / "checkpoints.sqlite"
    monkeypatch.setattr(workflow_module, "WORKSPACE_ROOT", tmp_path)
    monkeypatch.setattr(checkpointer_module, "WORKSPACE_ROOT", tmp_path)
    file_id = uuid.uuid4().hex
    conversion_id = uuid.uuid4().hex
    store = ExecutionStore(database)
    store.register_conversion(
        conversion_id,
        "sample_one.py",
        "2026-12-16T00:00:00+00:00",
        [{
            "id": file_id,
            "filename": "sample_one.py",
            "created_at": "2026-12-16T00:00:00+00:00",
            "provider": "ollama",
            "model_name": "test",
            "initial_state": {},
        }],
    )
    config = {
        "configurable": {
            "thread_id": file_id,
            "conversion_id": conversion_id,
        }
    }
    initial = {
        "uploaded_files": ["sample_project/sample_one.py"],
        "current_file": "sample_project/sample_one.py",
        "rewrite_count": MAX_REWRITE_ATTEMPTS,
        "execution_logs": [],
        "revision_history": [],
        "human_feedback_history": [],
        "provider": "ollama",
        "model_name": "test",
    }

    workflow = build_workflow()
    waiting = workflow.invoke(initial, config)
    assert waiting.get("__interrupt__")

    first_trace = store.get_file_trace(file_id)
    lifecycle = [event for event in first_trace["events"] if event["event_type"] == "lifecycle"]
    assert [event["status"] for event in lifecycle] == [
        "Approval Requested", "Waiting for Approval",
    ]
    assert not any(
        event["node"] == "human_approval" and event["event_type"] == "node"
        for event in first_trace["events"]
    )

    revised = workflow.invoke(
        Command(resume={"action": "revise", "feedback": "Add usage details"}),
        config,
    )
    assert revised.get("__interrupt__")

    rebuilt = build_workflow()
    completed = rebuilt.invoke(Command(resume={"action": "approve"}), config)
    assert completed["processing_status"] == "saved"

    trace = store.get_file_trace(file_id)
    events = trace["events"]
    assert [event["execution_order"] for event in events] == list(range(1, len(events) + 1))
    approval_cycles = {
        event["approval_cycle_id"]
        for event in events
        if event["status"] == "Waiting for Approval"
    }
    assert len(approval_cycles) == 2
    node_events = [event["node"] for event in events if event["event_type"] == "node"]
    assert node_events[-1] == "save_docs"
    assert "human_revision_docs" in node_events
    assert not any(
        event["event_type"] == "node"
        for event in events[events.index(next(e for e in events if e["node"] == "save_docs")) + 1:]
    )
    store.update_file_status(file_id, "Completed", completed)
    store.mark_conversion_complete(conversion_id, "Completed")
    assert store.list_conversions()[0]["status"] == "Completed"


def test_node_retry_budget_is_two_and_resume_updates_checkpoint_settings(monkeypatch, tmp_path):
    from app.execution_store import ExecutionStore
    import app.graph.checkpointer as checkpointer_module
    import app.graph.workflow as workflow_module

    def fail_generation(*args, **kwargs):
        raise DocumentationGenerationError("Invalid LLM connection settings")

    monkeypatch.setattr(workflow_nodes, "generate_documentation", fail_generation)
    monkeypatch.setattr(workflow_module, "WORKSPACE_ROOT", tmp_path)
    monkeypatch.setattr(checkpointer_module, "WORKSPACE_ROOT", tmp_path)
    store = ExecutionStore(tmp_path / "checkpoints.sqlite")
    file_id = uuid.uuid4().hex
    conversion_id = uuid.uuid4().hex
    store.register_conversion(
        conversion_id,
        "sample_one.py",
        "2026-12-16T00:00:00+00:00",
        [{
            "id": file_id,
            "filename": "sample_one.py",
            "created_at": "2026-12-16T00:00:00+00:00",
            "provider": "ollama",
            "model_name": "invalid",
            "initial_state": {},
        }],
    )
    config = {
        "configurable": {
            "thread_id": file_id,
            "conversion_id": conversion_id,
        }
    }
    workflow = build_workflow()
    initial = {
        "uploaded_files": ["sample_project/sample_one.py"],
        "current_file": "sample_project/sample_one.py",
        "rewrite_count": 0,
        "execution_logs": [],
        "revision_history": [],
        "human_feedback_history": [],
        "provider": "ollama",
        "model_name": "invalid",
    }

    with pytest.raises(DocumentationGenerationError):
        workflow.invoke(initial, config)

    failed_trace = store.get_file_trace(file_id)
    assert len([event for event in failed_trace["events"] if event["event_type"] == "retry"]) == 2
    assert [event["node"] for event in failed_trace["events"] if event["status"] == "Completed"].count(
        "input_guardrail"
    ) == 1
    assert [event["node"] for event in failed_trace["events"] if event["status"] == "Completed"].count(
        "read_and_analyze"
    ) == 1

    monkeypatch.setattr(
        workflow_nodes,
        "generate_documentation",
        lambda source, analysis, provider, model_name:
            generate_documentation_deterministic(source, analysis),
    )
    workflow.update_state(config, {"provider": "ollama", "model_name": "corrected-model"})
    resumed = workflow.invoke(None, config)

    assert resumed.get("__interrupt__")
    assert resumed["model_name"] == "corrected-model"
    trace = store.get_file_trace(file_id)
    assert len([event for event in trace["events"] if event["event_type"] == "retry"]) == 2
    assert [event["node"] for event in trace["events"] if event["status"] == "Completed"].count(
        "input_guardrail"
    ) == 1
