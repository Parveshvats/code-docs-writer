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
    monkeypatch.setattr(api, "_workflow_instance", fake_workflow)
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
