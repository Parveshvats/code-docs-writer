import base64
import binascii
import json
import uuid
import zlib
from typing import Any


HISTORY_STORAGE_KEY = "docuflow:conversions:v1"
MAX_BROWSER_STORAGE_BYTES = 4 * 1024 * 1024
PERSISTED_STATE_KEYS = (
    "processing_status",
    "documented_source",
    "readme_content",
    "file_analysis",
    "function_metadata",
    "function_call_graph",
    "review_result",
    "review_feedback",
    "rewrite_count",
    "approval_status",
    "source_integrity_status",
    "guardrail_errors",
    "revision_history",
    "revision_error",
    "output_paths",
)


def _minimal_analysis(analysis: dict[str, Any]) -> dict[str, Any]:
    return {
        "filename": analysis.get("filename", ""),
        "functions": [{"name": function.get("name", "")} for function in analysis.get("functions", [])],
        "classes": [
            {
                "name": class_info.get("name", ""),
                "methods": [
                    {"name": method.get("name", "")}
                    for method in class_info.get("methods", [])
                ],
            }
            for class_info in analysis.get("classes", [])
        ],
        "calls": analysis.get("calls", []),
    }


def history_record(thread_id: str, item: dict[str, Any]) -> dict[str, Any]:
    state = item.get("state", {})
    persisted_state = {
        key: state[key]
        for key in PERSISTED_STATE_KEYS
        if key in state
    }
    if isinstance(persisted_state.get("file_analysis"), dict):
        persisted_state["file_analysis"] = _minimal_analysis(persisted_state["file_analysis"])

    return {
        "id": thread_id,
        "filename": item.get("filename", "Untitled"),
        "created_at": item.get("created_at", ""),
        "state": persisted_state,
        "awaiting_approval": bool(state.get("__interrupt__")),
        "action_message": item.get("action_message", ""),
        "action_error": item.get("action_error", ""),
    }


def encode_history(items: dict[str, dict[str, Any]]) -> tuple[str, int]:
    records = [
        history_record(thread_id, item)
        for thread_id, item in items.items()
    ]
    document = json.dumps(
        {"version": 1, "items": records},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    encoded = "z1:" + base64.b64encode(zlib.compress(document, level=6)).decode("ascii")
    storage_bytes = len(json.dumps(encoded).encode("utf-16-le"))
    if storage_bytes > MAX_BROWSER_STORAGE_BYTES:
        raise ValueError(
            "Browser history storage is full. Remove older conversions before "
            "saving this result to browser storage."
        )
    return encoded, storage_bytes


def decode_history(value: Any) -> dict[str, dict[str, Any]]:
    if value in (None, ""):
        return {}
    if not isinstance(value, str):
        raise ValueError("Saved browser history has an unsupported format.")

    try:
        if value.startswith("z1:"):
            compressed = base64.b64decode(value[3:], validate=True)
            decoder = zlib.decompressobj()
            document_bytes = decoder.decompress(compressed, 16 * 1024 * 1024 + 1)
            if len(document_bytes) > 16 * 1024 * 1024 or decoder.unconsumed_tail:
                raise ValueError("Saved browser history is too large to load.")
            document_bytes += decoder.flush()
            if len(document_bytes) > 16 * 1024 * 1024:
                raise ValueError("Saved browser history is too large to load.")
            document = document_bytes.decode("utf-8")
        else:
            document = value
        payload = json.loads(document)
    except (
        ValueError,
        binascii.Error,
        zlib.error,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ) as exc:
        raise ValueError("Saved browser history could not be read.") from exc

    if not isinstance(payload, dict) or payload.get("version") != 1:
        raise ValueError("Saved browser history uses an unsupported version.")

    items = payload.get("items")
    if not isinstance(items, list):
        raise ValueError("Saved browser history is missing its conversion list.")

    restored: dict[str, dict[str, Any]] = {}
    for record in items:
        if not isinstance(record, dict):
            raise ValueError("Saved browser history contains an invalid conversion.")
        thread_id = record.get("id")
        filename = record.get("filename")
        state = record.get("state")
        created_at = record.get("created_at", "")
        if (
            not isinstance(thread_id, str)
            or len(thread_id) != 32
            or uuid.UUID(thread_id).hex != thread_id
            or not isinstance(filename, str)
            or not isinstance(state, dict)
            or not isinstance(created_at, str)
            or (
                "processing_status" in state
                and not isinstance(state["processing_status"], str)
            )
        ):
            raise ValueError("Saved browser history contains an invalid conversion.")
        processing_status = state.get("processing_status")
        if isinstance(processing_status, str) and processing_status in {"queued", "processing"}:
            state["processing_status"] = "interrupted"
            action_error = "Processing was interrupted before completion. Start a new conversion to retry."
        else:
            action_error = record.get("action_error", "")
        state.pop("__interrupt__", None)
        if record.get("awaiting_approval"):
            state["__interrupt__"] = True
        restored[thread_id] = {
            "filename": filename,
            "created_at": created_at,
            "state": state,
            "config": {"configurable": {"thread_id": thread_id}},
            "action_message": record.get("action_message", ""),
            "action_error": action_error,
        }
    return restored
