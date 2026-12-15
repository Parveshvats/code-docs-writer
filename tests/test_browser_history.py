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
    assert restored[first_id]["state"]["__interrupt__"] is True
    assert restored[first_id]["config"]["configurable"]["thread_id"] == first_id
    assert restored[first_id]["state"]["file_analysis"]["functions"] == [{"name": "first"}]
    assert restored[second_id]["state"]["processing_status"] == "saved"
    assert restored[second_id]["action_message"] == "Saved"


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

    assert restored[thread_id]["state"]["processing_status"] == "interrupted"
    assert "interrupted" in restored[thread_id]["action_error"]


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
        assert "invalid conversion" in str(exc)
    else:
        raise AssertionError("Invalid processing status should fail explicitly.")
