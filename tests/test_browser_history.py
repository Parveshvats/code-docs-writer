import uuid

from app.ui.browser_history import decode_history, encode_history


def test_history_round_trip_restores_separate_pages_and_approval_marker():
    first_id = uuid.uuid4().hex
    second_id = uuid.uuid4().hex
    conversions = {
        first_id: {
            "filename": "first.py",
            "created_at": "2026-01-01T00:00:00+00:00",
            "config": {"configurable": {"thread_id": first_id}},
            "state": {
                "documented_source": "def first():\n    \"\"\"First function.\"\"\"\n",
                "human_feedback_history": [
                    {"feedback": "Add usage details", "status": "completed"},
                    {"feedback": "Clarify the return value", "status": "failed"},
                ],
                "file_analysis": {
                    "filename": "first.py",
                    "functions": [{"name": "first", "source": "not persisted"}],
                    "classes": [],
                    "calls": [],
                },
                "__interrupt__": [object()],
            },
            "action_message": "",
            "action_error": "",
        },
        second_id: {
            "filename": "second.py",
            "created_at": "2026-01-02T00:00:00+00:00",
            "config": {"configurable": {"thread_id": second_id}},
            "state": {"processing_status": "saved"},
            "action_message": "Saved",
            "action_error": "",
        },
    }

    encoded, storage_bytes = encode_history(conversions)
    restored = decode_history(encoded)

    assert storage_bytes > 0
    assert set(restored) == {first_id, second_id}
    first_file = restored[first_id]["files"][0]
    second_file = restored[second_id]["files"][0]
    assert first_file["state"]["__interrupt__"] is True
    assert first_file["state"]["human_feedback_history"] == [
        {"feedback": "Add usage details", "status": "completed"},
        {"feedback": "Clarify the return value", "status": "failed"},
    ]
    assert first_file["config"]["configurable"]["thread_id"] == first_id
    assert first_file["state"]["file_analysis"]["functions"] == [{"name": "first"}]
    assert second_file["state"]["processing_status"] == "saved"
    assert second_file["action_message"] == "Saved"


def test_batch_history_restores_as_one_conversation_with_multiple_files():
    conversation_id = uuid.uuid4().hex
    first_file_id = uuid.uuid4().hex
    second_file_id = uuid.uuid4().hex
    conversations = {
        conversation_id: {
            "filename": "first.py + 1 more",
            "created_at": "2026-01-03T00:00:00+00:00",
            "files": [
                {
                    "id": first_file_id,
                    "filename": "first.py",
                    "provider": "ollama",
                    "model_name": "qwen-test",
                    "state": {"processing_status": "reviewed"},
                    "config": {"configurable": {"thread_id": first_file_id}},
                },
                {
                    "id": second_file_id,
                    "filename": "second.py",
                    "state": {"processing_status": "saved"},
                    "config": {"configurable": {"thread_id": second_file_id}},
                },
            ],
        }
    }

    encoded, _ = encode_history(conversations)
    restored = decode_history(encoded)

    assert list(restored) == [conversation_id]
    assert [file["filename"] for file in restored[conversation_id]["files"]] == [
        "first.py",
        "second.py",
    ]
    assert [
        file["config"]["configurable"]["thread_id"]
        for file in restored[conversation_id]["files"]
    ] == [first_file_id, second_file_id]
    assert restored[conversation_id]["files"][0]["provider"] == "ollama"
    assert restored[conversation_id]["files"][0]["model_name"] == "qwen-test"


def test_history_rejects_malformed_browser_data():
    assert decode_history(None) == {}
    try:
        decode_history("not valid history")
    except ValueError as exc:
        assert "could not be read" in str(exc)
    else:
        raise AssertionError("Malformed browser history should fail explicitly.")


def test_history_marks_in_progress_runs_interrupted_after_reload():
    thread_id = uuid.uuid4().hex
    encoded, _ = encode_history(
        {
            thread_id: {
                "filename": "in_progress.py",
                "state": {"processing_status": "processing"},
            }
        }
    )

    restored = decode_history(encoded)

    file = restored[thread_id]["files"][0]
    assert file["state"]["processing_status"] == "interrupted"
    assert "interrupted" in file["action_error"]


def test_history_rejects_non_string_processing_status():
    thread_id = uuid.uuid4().hex
    encoded, _ = encode_history(
        {
            thread_id: {
                "filename": "invalid.py",
                "state": {"processing_status": ["processing"]},
            }
        }
    )

    try:
        decode_history(encoded)
    except ValueError as exc:
        assert "invalid file" in str(exc)
    else:
        raise AssertionError("Invalid processing status should fail explicitly.")
