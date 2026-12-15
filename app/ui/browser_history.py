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
    "human_feedback_history",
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


def _file_history_record(file_id: str, item: dict[str, Any]) -> dict[str, Any]:
    state = item.get("state", {})
    persisted_state = {
        key: state[key]
        for key in PERSISTED_STATE_KEYS
        if key in state
    }
    if isinstance(persisted_state.get("file_analysis"), dict):
        persisted_state["file_analysis"] = _minimal_analysis(persisted_state["file_analysis"])

    return {
        "id": file_id,
        "filename": item.get("filename", "Untitled"),
        "created_at": item.get("created_at", ""),
        "provider": item.get("provider", state.get("provider", "")),
        "model_name": item.get("model_name", state.get("model_name", "")),
        "state": persisted_state,
        "awaiting_approval": bool(state.get("__interrupt__")),
        "action_message": item.get("action_message", ""),
        "action_error": item.get("action_error", ""),
    }


def history_record(conversation_id: str, item: dict[str, Any]) -> dict[str, Any]:
    files = item.get("files")
    if files is None:
        files = [{"id": conversation_id, **item}]
    return {
        "id": conversation_id,
        "filename": item.get("filename", "Untitled"),
        "created_at": item.get("created_at", ""),
        "files": [
            _file_history_record(file_item["id"], file_item)
            for file_item in files
        ],
    }


def encode_history(items: dict[str, dict[str, Any]]) -> tuple[str, int]:
    records = [
        history_record(conversation_id, item)
        for conversation_id, item in items.items()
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
        conversation_id = record.get("id")
        filename = record.get("filename")
        created_at = record.get("created_at", "")
        if (
            not isinstance(conversation_id, str)
            or len(conversation_id) != 32
            or uuid.UUID(conversation_id).hex != conversation_id
            or not isinstance(filename, str)
            or not isinstance(created_at, str)
        ):
            raise ValueError("Saved browser history contains an invalid conversion.")
        file_records = record.get("files")
        if file_records is None:
            file_records = [{
                "id": conversation_id,
                "filename": filename,
                "created_at": created_at,
                "state": record.get("state"),
                "awaiting_approval": record.get("awaiting_approval"),
                "action_message": record.get("action_message", ""),
                "action_error": record.get("action_error", ""),
            }]
        if not isinstance(file_records, list) or not file_records:
            raise ValueError("Saved browser history contains an invalid file list.")

        restored_files = []
        for file_record in file_records:
            if not isinstance(file_record, dict):
                raise ValueError("Saved browser history contains an invalid file.")
            file_id = file_record.get("id")
            file_name = file_record.get("filename")
            file_created_at = file_record.get("created_at", "")
            state = file_record.get("state")
            provider = file_record.get("provider", state.get("provider", "") if isinstance(state, dict) else "")
            model_name = file_record.get("model_name", state.get("model_name", "") if isinstance(state, dict) else "")
            if (
                not isinstance(file_id, str)
                or len(file_id) != 32
                or uuid.UUID(file_id).hex != file_id
                or not isinstance(file_name, str)
                or not isinstance(file_created_at, str)
                or not isinstance(state, dict)
                or not isinstance(provider, str)
                or not isinstance(model_name, str)
                or (
                    "processing_status" in state
                    and not isinstance(state["processing_status"], str)
                )
            ):
                raise ValueError("Saved browser history contains an invalid file.")
            processing_status = state.get("processing_status")
            if processing_status in {"queued", "processing"}:
                state["processing_status"] = "interrupted"
                action_error = (
                    "Processing was interrupted before completion. Start a new conversion to retry."
                )
            else:
                action_error = file_record.get("action_error", "")
            state.pop("__interrupt__", None)
            if file_record.get("awaiting_approval"):
                state["__interrupt__"] = True
            restored_files.append({
                "id": file_id,
                "filename": file_name,
                "created_at": file_created_at,
                "provider": provider,
                "model_name": model_name,
                "state": state,
                "config": {"configurable": {"thread_id": file_id}},
                "action_message": file_record.get("action_message", ""),
                "action_error": action_error,
            })

        restored[conversation_id] = {
            "filename": filename,
            "created_at": created_at,
            "files": restored_files,
        }
    return restored
