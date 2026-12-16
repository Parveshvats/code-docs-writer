import io
import json
import zipfile
from copy import deepcopy

import pytest
from langgraph.types import Command

from app import api


class InlineExecutor:
    def submit(self, function, *args):
        function(*args)


class FakeWorkflow:
    def __init__(self):
        self.states = {}

    def invoke(self, value, config):
        file_id = config["configurable"]["thread_id"]
        if isinstance(value, Command):
            state = deepcopy(self.states[file_id])
            action = value.resume["action"]
            if action == "revise":
                state.setdefault("human_feedback_history", []).append({
                    "feedback": value.resume["feedback"],
                    "status": "completed",
                })
                state["processing_status"] = "rewritten"
                state["__interrupt__"] = [{"value": {"action": "choose"}}]
            elif action == "approve":
                state["processing_status"] = "saved"
                state["approval_status"] = "approve"
                state.pop("__interrupt__", None)
            else:
                state["processing_status"] = "rejected"
                state.pop("__interrupt__", None)
            self.states[file_id] = state
            return state

        state = {
            **value,
            "processing_status": "reviewed",
            "documented_source": "def sample():\n    \"\"\"A sample.\"\"\"\n    return 1\n",
            "readme_content": "# Sample",
            "file_analysis": {"filename": "sample.py", "functions": [], "classes": [], "calls": []},
            "review_result": {"passed": True, "feedback": []},
            "__interrupt__": [{"value": {"action": "choose"}}],
        }
        self.states[file_id] = state
        return state

    def get_state(self, config):
        class Snapshot:
            values = self.states.get(config["configurable"]["thread_id"], {})

        return Snapshot()


@pytest.fixture
def client(tmp_path, monkeypatch):
    fake_workflow = FakeWorkflow()
    from app.execution_store import ExecutionStore
    test_store = ExecutionStore(tmp_path / "test_checkpoints.sqlite")
    monkeypatch.setattr(api, "_workflow_instance", fake_workflow)
    monkeypatch.setattr(api, "_execution_store", test_store)
    monkeypatch.setattr(api, "_executor", InlineExecutor())
    monkeypatch.setattr(api, "_conversions", {})
    monkeypatch.setattr(api, "_file_items", {})
    monkeypatch.setattr(api, "WORKSPACE_ROOT", tmp_path)
    monkeypatch.setattr(api, "OUTPUT_ROOT", tmp_path / "output")
    monkeypatch.setattr(api, "print_execution_graph", lambda _workflow: None)
    api.app.config.update(TESTING=True)
    return api.app.test_client()


def create_upload(client, file_ids=None, filenames=("sample.py",), headers=None):
    conversation_id = "a" * 32
    file_ids = file_ids or [f"{index + 1:032x}" for index in range(len(filenames))]
    data = {
        "conversation_id": conversation_id,
        "provider": "ollama",
        "model_name": "qwen-test",
        "file_ids": json.dumps(file_ids),
        "files": [
            (io.BytesIO(b"def sample():\n    return 1\n"), filename)
            for filename in filenames
        ],
    }
    return client.post(
        "/api/conversions",
        data=data,
        content_type="multipart/form-data",
        headers=headers,
    )


def test_config_and_workflow_diagram_are_served(client):
    config = client.get("/api/config")
    diagram = client.get("/api/workflow.svg")

    assert config.status_code == 200
    assert config.json["providers"] == ["groq", "ollama"]
    assert "GROQ_API_KEY" not in config.get_data(as_text=True)
    assert diagram.status_code == 200
    assert b"<svg" in diagram.data


def test_conversion_upload_groups_files_and_exposes_review_state(client):
    response = create_upload(
        client,
        filenames=("one.py", "two.py"),
        headers={"Origin": "http://localhost"},
    )

    assert response.status_code == 202
    assert response.json["filename"] == "one.py + 1 more"
    assert len(response.json["files"]) == 2
    assert all(file["state"]["__interrupt__"] for file in response.json["files"])
    assert all(file["provider"] == "ollama" for file in response.json["files"])
    assert all(file["model_name"] == "qwen-test" for file in response.json["files"])
    assert "current_file" not in response.get_data(as_text=True)
    assert ".uploads" not in response.get_data(as_text=True)
    graph = client.get(f"/api/files/{response.json['files'][0]['id']}/call-graph.svg")
    assert graph.status_code == 200
    assert b"<svg" in graph.data


def test_human_revision_and_approval_resume_the_file_thread(client):
    upload = create_upload(client)
    file_id = upload.json["files"][0]["id"]

    revision = client.post(
        f"/api/files/{file_id}/actions",
        json={"action": "revise", "feedback": "Add an example"},
    )
    approval = client.post(
        f"/api/files/{file_id}/actions",
        json={"action": "approve"},
    )

    assert revision.status_code == 200
    assert revision.json["state"]["__interrupt__"] is True
    assert revision.json["state"]["human_feedback_history"] == [
        {"feedback": "Add an example", "status": "completed"},
    ]
    assert approval.status_code == 200
    assert approval.json["state"]["processing_status"] == "saved"
    assert approval.json["action_message"] == "Approved documentation has been saved."
    events = approval.json["state"]["execution_trace"]["events"]
    assert [event["execution_order"] for event in events] == list(range(1, len(events) + 1))
    assert [event["status"] for event in events if event["event_type"] == "lifecycle"] == [
        "Approval Requested",
        "Waiting for Approval",
        "Revision Requested",
        "Workflow Resumed",
        "Approval Requested",
        "Waiting for Approval",
        "User Approved",
        "Workflow Resumed",
    ]
    lifecycle_events = [event for event in events if event["event_type"] == "lifecycle"]
    first_cycle = lifecycle_events[0]["approval_cycle_id"]
    second_cycle = lifecycle_events[4]["approval_cycle_id"]
    assert first_cycle == lifecycle_events[1]["approval_cycle_id"]
    assert first_cycle == lifecycle_events[2]["approval_cycle_id"]
    assert first_cycle == lifecycle_events[3]["approval_cycle_id"]
    assert second_cycle == lifecycle_events[5]["approval_cycle_id"]
    assert second_cycle == lifecycle_events[6]["approval_cycle_id"]
    assert second_cycle == lifecycle_events[7]["approval_cycle_id"]


def test_approved_output_zip_is_available_only_for_files_inside_output_root(client, tmp_path):
    upload = create_upload(client)
    file_id = upload.json["files"][0]["id"]
    output = api.OUTPUT_ROOT / "documented_source" / "sample_documented.py"
    output.parent.mkdir(parents=True)
    output.write_text("def sample():\n    pass\n", encoding="utf-8")
    api._workflow_instance.states[file_id]["output_paths"] = {
        "documented_source": str(output),
    }

    approval = client.post(f"/api/files/{file_id}/actions", json={"action": "approve"})
    archive = client.get(f"/api/files/{file_id}/download.zip")
    outside = tmp_path / "outside.py"
    outside.write_text("not allowed", encoding="utf-8")
    api._workflow_instance.states[file_id]["output_paths"] = {
        "documented_source": str(outside),
    }
    rejected_archive = client.get(f"/api/files/{file_id}/download.zip")

    assert approval.status_code == 200
    assert archive.status_code == 200
    with zipfile.ZipFile(io.BytesIO(archive.data)) as contents:
        assert contents.namelist() == ["documented_source/sample_documented.py"]
    assert rejected_archive.status_code == 400
    assert "outside" in rejected_archive.json["error"]


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("provider", "unknown", "supported model provider"),
        ("model_name", "", "model name"),
    ],
)
def test_conversion_rejects_invalid_model_settings(client, field, value, message):
    data = {
        "conversation_id": "b" * 32,
        "provider": "ollama",
        "model_name": "qwen-test",
        "file_ids": json.dumps(["c" * 32]),
        "files": (io.BytesIO(b"def sample():\n    return 1\n"), "sample.py"),
    }
    data[field] = value
    response = client.post("/api/conversions", data=data)

    assert response.status_code == 400
    assert message in response.json["error"]


def test_conversion_rejects_path_like_or_unsupported_uploads(client):
    response = client.post(
        "/api/conversions",
        data={
            "conversation_id": "d" * 32,
            "provider": "ollama",
            "model_name": "qwen-test",
            "file_ids": json.dumps(["e" * 32]),
            "files": (io.BytesIO(b"not python"), "secrets.env"),
        },
    )

    assert response.status_code == 400
    assert "not a supported Python source file" in response.json["error"]


def test_mutating_api_rejects_cross_origin_uploads(client):
    response = client.post(
        "/api/conversions",
        data={
            "conversation_id": "f" * 32,
            "provider": "ollama",
            "model_name": "qwen-test",
            "file_ids": json.dumps(["1" * 32]),
            "files": (io.BytesIO(b"def sample():\n    return 1\n"), "sample.py"),
        },
        headers={"Origin": "https://example.invalid"},
    )

    assert response.status_code == 403
    assert "Cross-origin" in response.json["error"]


def test_persistent_execution_store_records_resume_and_retry_events(tmp_path):
    from app.execution_store import ExecutionStore

    store = ExecutionStore(tmp_path / "execution.sqlite")
    conversation_id = "1" * 32
    file_id = "2" * 32
    store.register_conversion(
        conversation_id,
        "sample.py",
        "2026-12-16T00:00:00+00:00",
        [{
            "id": file_id,
            "filename": "sample.py",
            "created_at": "2026-12-16T00:00:00+00:00",
            "provider": "ollama",
            "model_name": "test",
            "initial_state": {"uploaded_files": ["secret-path/sample.py"]},
        }],
    )
    store.update_file_status(file_id, "Failed", {"processing_status": "error"})
    store.add_event(
        file_id, conversation_id, "write_docs", 1, "Retrying",
        retry_attempt=1, error="temporary network failure", event_type="retry",
    )
    store.add_event(
        file_id, conversation_id, "write_docs", 2, "Completed",
        checkpoint="write_docs", event_type="node",
    )
    store.add_event(
        file_id, conversation_id, "workflow", 0, "Running",
        checkpoint="write_docs", event_type="resume",
    )

    trace = store.get_file_trace(file_id)
    assert trace["last_checkpoint"] == "write_docs"
    assert {event["status"] for event in trace["events"]} == {
        "Retrying", "Completed", "Running",
    }
    retry_event = next(event for event in trace["events"] if event["status"] == "Retrying")
    assert retry_event["retry_attempt"] == 1
    assert "secret-path" not in str(trace)


def test_manual_resume_returns_duplicate_execution_conflict(client):
    upload = create_upload(client)
    file_id = upload.json["files"][0]["id"]
    lock = api._get_execution_lock(file_id)
    with lock:
        response = client.post(f"/api/files/{file_id}/resume")

    assert response.status_code == 409
    assert "already running" in response.json["error"]


def test_resume_updates_model_settings_in_saved_checkpoint(client, monkeypatch):
    upload = create_upload(client)
    file_id = upload.json["files"][0]["id"]

    class ConfigurableResumeWorkflow:
        def __init__(self):
            self.values = {"provider": "ollama", "model_name": "old-model"}
            self.updated = None

        def get_state(self, _config):
            class Snapshot:
                pass

            snapshot = Snapshot()
            snapshot.values = self.values
            return snapshot

        def update_state(self, _config, values):
            self.updated = values
            self.values.update(values)

        def invoke(self, value, _config):
            assert value is None
            return {**self.values, "processing_status": "saved"}

    workflow = ConfigurableResumeWorkflow()
    monkeypatch.setattr(api, "_workflow_instance", workflow)
    response = client.post(
        f"/api/files/{file_id}/resume",
        json={"provider": "groq", "model_name": "corrected-model"},
    )

    assert response.status_code == 200
    assert workflow.updated == {"provider": "groq", "model_name": "corrected-model"}
    assert response.json["state"]["model_name"] == "corrected-model"


def test_api_does_not_retry_the_entire_workflow_after_node_failure(client):
    class FailedWorkflow:
        calls = 0

        def invoke(self, _value, _config):
            self.calls += 1
            raise RuntimeError("node retry budget exhausted")

    workflow = FailedWorkflow()
    with pytest.raises(RuntimeError, match="retry budget exhausted"):
        api._invoke_workflow(
            workflow,
            {},
            {"configurable": {"thread_id": "7" * 32}},
        )

    assert workflow.calls == 1


def test_duplicate_detection_for_exact_and_filename_mismatches(client):
    first = create_upload(client, filenames=("sample.py",))
    assert first.status_code == 202

    exact = client.post(
        "/api/uploads/check",
        data={"files": (io.BytesIO(b"def sample():\n    return 1\n"), "sample.py")},
        content_type="multipart/form-data",
    )
    assert exact.status_code == 200
    assert exact.json["files"][0]["matches"][0]["reason"] == "exact_duplicate"

    same_name = client.post(
        "/api/uploads/check",
        data={"files": (io.BytesIO(b"def changed():\n    return 2\n"), "sample.py")},
        content_type="multipart/form-data",
    )
    assert same_name.status_code == 200
    assert same_name.json["files"][0]["matches"][0]["reason"] == "same_filename"

    renamed = client.post(
        "/api/uploads/check",
        data={"files": (io.BytesIO(b"def sample():\n    return 1\n"), "renamed.py")},
        content_type="multipart/form-data",
    )
    assert renamed.status_code == 200
    assert renamed.json["files"][0]["matches"][0]["reason"] == "identical_content"


def test_active_duplicate_is_blocked_but_convert_again_is_allowed(client):
    first = create_upload(client, filenames=("sample.py",))
    assert first.status_code == 202

    duplicate = client.post(
        "/api/conversions",
        data={
            "conversation_id": "3" * 32,
            "provider": "ollama",
            "model_name": "qwen-test",
            "file_ids": json.dumps(["4" * 32]),
            "files": (io.BytesIO(b"def sample():\n    return 1\n"), "sample.py"),
        },
        content_type="multipart/form-data",
    )
    assert duplicate.status_code == 409

    convert_again = client.post(
        "/api/conversions",
        data={
            "conversation_id": "5" * 32,
            "provider": "ollama",
            "model_name": "qwen-test",
            "file_ids": json.dumps(["6" * 32]),
            "allow_duplicate": "true",
            "files": (io.BytesIO(b"def sample():\n    return 1\n"), "sample.py"),
        },
        content_type="multipart/form-data",
    )
    assert convert_again.status_code == 202


def test_hitl_action_and_approval_are_recorded_in_execution_trace(client):
    upload = create_upload(client)
    file_id = upload.json["files"][0]["id"]

    approval = client.post(
        f"/api/files/{file_id}/actions",
        json={"action": "approve"},
    )

    assert approval.status_code == 200
    events = approval.json["state"]["execution_trace"]["events"]
    action_events = [event for event in events if event["event_type"] == "lifecycle"]
    assert action_events
    assert any(
        event["status"] == "User Approved"
        and event["action_details"]["action"] == "approve"
        for event in action_events
    )


def test_hitl_rejection_is_recorded_as_termination(client):
    upload = create_upload(client)
    file_id = upload.json["files"][0]["id"]
    rejection = client.post(
        f"/api/files/{file_id}/actions",
        json={"action": "reject"},
    )
    assert rejection.status_code == 200
    assert rejection.json["state"]["processing_status"] == "rejected"
    events = rejection.json["state"]["execution_trace"]["events"]
    assert any(
        event["event_type"] == "lifecycle"
        and event["status"] == "User Rejected"
        and event["action_details"].get("action") == "reject"
        for event in events
    )
