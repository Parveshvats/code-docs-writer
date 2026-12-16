import io
import json
import os
import re
import threading
import uuid
import zipfile
import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from flask import Flask, jsonify, request, send_file, send_from_directory
from langgraph.types import Command
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.utils import secure_filename

from app.config.settings import (
    MAX_FILE_SIZE_BYTES,
    MAX_REWRITE_ATTEMPTS,
    OUTPUT_ROOT,
    SUPPORTED_EXTENSIONS,
    WORKSPACE_ROOT,
)
from app.graph.visualization import render_call_graph_svg, render_workflow_svg
from app.graph.workflow import build_workflow, print_execution_graph
from app.execution_store import ExecutionStore, utc_now


MAX_UPLOAD_FILES = 20
MAX_FEEDBACK_LENGTH = 5000
MAX_MODEL_NAME_LENGTH = 200
_THREAD_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
_PUBLIC_STATE_KEYS = (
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
    "provider",
    "model_name",
)

app = Flask(__name__, static_folder="web", static_url_path="/assets")
app.config["MAX_CONTENT_LENGTH"] = MAX_FILE_SIZE_BYTES * MAX_UPLOAD_FILES + 1024 * 1024

_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="docuflow")
_workflow_instance = None
_workflow_instance_lock = threading.Lock()
_workflow_call_lock = threading.RLock()
_conversions_lock = threading.RLock()
_conversions: dict[str, dict[str, Any]] = {}
_file_items: dict[str, dict[str, Any]] = {}
_execution_store = ExecutionStore(WORKSPACE_ROOT / "checkpoints.sqlite")
_execution_locks: dict[str, threading.Lock] = {}
_execution_locks_lock = threading.Lock()
_upload_hash_lock = threading.Lock()
_upload_hashes: set[str] = set()


class DuplicateExecutionError(ValueError):
    pass


@app.before_request
def reject_cross_origin_mutations():
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return None
    origin = request.headers.get("Origin")
    if origin:
        try:
            origin_parts = urlsplit(origin)
            origin_host = origin_parts.netloc.lower()
            origin_name = (origin_parts.hostname or "").lower()
            request_name = (urlsplit(f"//{request.host}").hostname or "").lower()
            origin_scheme = origin_parts.scheme.lower()
        except ValueError:
            origin_host = ""
            origin_name = ""
            request_name = ""
            origin_scheme = ""
        if (
            origin_host != request.host.lower()
            or origin_name not in {"localhost", "127.0.0.1"}
            or request_name not in {"localhost", "127.0.0.1"}
            or origin_scheme != request.scheme.lower()
        ):
            return jsonify(error="Cross-origin requests are not allowed."), 403
    return None


def _get_workflow():
    global _workflow_instance
    with _workflow_instance_lock:
        if _workflow_instance is None:
            _workflow_instance = build_workflow()
        return _workflow_instance


def _get_execution_lock(file_id: str) -> threading.Lock:
    with _execution_locks_lock:
        if file_id not in _execution_locks:
            _execution_locks[file_id] = threading.Lock()
        return _execution_locks[file_id]


def _invoke_workflow(workflow, value, config):
    with _workflow_call_lock:
        return workflow.invoke(value, config)


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if hasattr(value, "model_dump"):
        return _json_safe(value.model_dump())
    return str(value)


def _public_state(state: dict[str, Any] | None) -> dict[str, Any]:
    state = state or {}
    public = {
        key: _json_safe(state[key])
        for key in _PUBLIC_STATE_KEYS
        if key in state
    }
    if state.get("__interrupt__"):
        public["__interrupt__"] = True
    return public


def _serialize_file(item: dict[str, Any]) -> dict[str, Any]:
    state = _public_state(item.get("state"))
    try:
        trace = _execution_store.get_file_trace(item["id"])
        state["execution_trace"] = trace
    except Exception:
        state["execution_trace"] = {"events": [], "status": "Unknown", "last_checkpoint": None}
    return {
        "id": item["id"],
        "filename": item["filename"],
        "created_at": item["created_at"],
        "provider": item["provider"],
        "model_name": item["model_name"],
        "state": state,
        "action_message": item.get("action_message", ""),
        "action_error": item.get("action_error", ""),
    }


def _serialize_conversion(item: dict[str, Any]) -> dict[str, Any]:
    with _conversions_lock:
        return {
            "id": item["id"],
            "filename": item["filename"],
            "created_at": item["created_at"],
            "files": [_serialize_file(file_item) for file_item in item["files"]],
        }


def _save_upload(filename: str, contents: bytes) -> Path:
    workspace = WORKSPACE_ROOT.resolve()
    directory = (workspace / ".uploads").resolve()
    if not directory.is_relative_to(workspace):
        raise ValueError("Upload directory is outside the configured workspace.")
    directory.mkdir(parents=True, exist_ok=True)
    safe_name = secure_filename(filename) or "upload.py"
    stem, suffix = Path(safe_name).stem, Path(safe_name).suffix
    for counter in range(10000):
        candidate_name = safe_name if counter == 0 else f"{stem}_{counter}{suffix}"
        target = directory / candidate_name
        if not target.resolve().is_relative_to(directory):
            raise ValueError("Upload path is outside the configured upload directory.")
        try:
            with target.open("xb") as destination:
                destination.write(contents)
            return target
        except FileExistsError:
            continue
    raise OSError("Could not allocate a unique upload path.")


def _process_conversion(conversation_id: str) -> None:
    with _conversions_lock:
        conversation = _conversions.get(conversation_id)
        if conversation is None:
            return
        file_items = list(conversation["files"])

    try:
        workflow = _get_workflow()
        print_execution_graph(workflow)
    except Exception as exc:
        with _conversions_lock:
            for item in file_items:
                item.pop("initial_state", None)
                item["state"] = {
                    "processing_status": "error",
                    "provider": item["provider"],
                    "model_name": item["model_name"],
                    "guardrail_errors": [f"Could not start the documentation workflow: {exc}"],
                }
        return
    for item in file_items:
        with _conversions_lock:
            item["state"] = {
                "processing_status": "processing",
                "provider": item["provider"],
                "model_name": item["model_name"],
            }
        _execution_store.update_file_status(item["id"], "Running", {"processing_status": "processing"})
        try:
            item["config"]["configurable"]["conversion_id"] = conversation_id
            with _get_execution_lock(item["id"]):
                result = _invoke_workflow(
                    workflow,
                    item["initial_state"],
                    item["config"],
                )
        except Exception as exc:
            result = {
                "processing_status": "error",
                "provider": item["provider"],
                "model_name": item["model_name"],
                "guardrail_errors": [f"Processing failed: {exc}"],
            }
            _execution_store.update_file_status(
                item["id"], "Failed", {"processing_status": "error"}
            )
        with _conversions_lock:
            item.pop("initial_state", None)
            item["state"] = result
        if result.get("processing_status") == "saved":
            _execution_store.update_file_status(item["id"], "Completed", _json_safe(result))
        elif result.get("__interrupt__"):
            result["processing_status"] = "waiting_for_approval"
            _execution_store.update_file_status(item["id"], "Awaiting Approval", _json_safe(result))
        elif result.get("processing_status") == "blocked":
            _execution_store.update_file_status(item["id"], "Blocked", _json_safe(result))
        elif result.get("processing_status") not in {"error", "blocked"}:
            _execution_store.update_file_status(item["id"], "Interrupted", _json_safe(result))

    terminal_status = "Completed"
    with _conversions_lock:
        for item in file_items:
            status = item["state"].get("processing_status")
            if status in {"processing", "queued"} or item["state"].get("__interrupt__"):
                terminal_status = "Running"
            elif status == "error":
                terminal_status = "Failed"
            elif status == "rejected" and terminal_status != "Failed":
                terminal_status = "Rejected"
    _execution_store.mark_conversion_complete(conversation_id, terminal_status)


def _state_for_file(file_id: str) -> dict[str, Any]:
    with _conversions_lock:
        item = _file_items.get(file_id)
        if item is not None:
            state = _public_state(item.get("state"))
            state["execution_trace"] = _execution_store.get_file_trace(file_id)
            return state

    config = {"configurable": {"thread_id": file_id}}
    with _workflow_call_lock:
        snapshot = _get_workflow().get_state(config)
    if not snapshot or not snapshot.values:
        raise LookupError("No saved conversion exists for this file.")
    state = _public_state(snapshot.values)
    state["execution_trace"] = _execution_store.get_file_trace(file_id)
    return state


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/config")
def get_config():
    provider = os.getenv("LLM_PROVIDER", "groq").strip().lower()
    if provider not in {"groq", "ollama"}:
        provider = "groq"
    return jsonify({
        "providers": ["groq", "ollama"],
        "provider": provider,
        "models": {
            "groq": os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
            "ollama": os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b"),
        },
        "max_file_size_bytes": MAX_FILE_SIZE_BYTES,
        "max_files": MAX_UPLOAD_FILES,
        "max_rewrite_attempts": MAX_REWRITE_ATTEMPTS,
    })


@app.get("/api/workflow.svg")
def workflow_svg():
    return app.response_class(render_workflow_svg(), mimetype="image/svg+xml")


@app.post("/api/uploads/check")
def check_uploaded_files():
    uploads = request.files.getlist("files")
    if not uploads:
        return jsonify(error="Choose at least one Python file."), 400
    if len(uploads) > MAX_UPLOAD_FILES:
        return jsonify(error=f"Choose no more than {MAX_UPLOAD_FILES} Python files."), 400
    results = []
    for upload in uploads:
        original_name = Path(upload.filename.replace("\\", "/")).name if upload.filename else ""
        if Path(original_name).suffix.lower() not in SUPPORTED_EXTENSIONS:
            return jsonify(error=f"{original_name or 'File'} is not a supported Python source file."), 400
        digest = hashlib.sha256()
        size = 0
        while True:
            chunk = upload.stream.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_FILE_SIZE_BYTES:
                return jsonify(error=f"{original_name} exceeds the configured file size limit."), 400
            digest.update(chunk)
        matches = _execution_store.find_duplicates(original_name, digest.hexdigest(), size)
        results.append({
            "filename": original_name,
            "sha256": digest.hexdigest(),
            "file_size": size,
            "matches": matches,
        })
    return jsonify({"files": results})


@app.post("/api/conversions")
def create_conversion():
    conversation_id = request.form.get("conversation_id", "")
    provider = request.form.get("provider", "").strip().lower()
    model_name = request.form.get("model_name", "").strip()
    uploads = request.files.getlist("files")
    allow_duplicate = request.form.get("allow_duplicate", "").strip().lower() in {"1", "true", "yes"}

    if not _THREAD_ID_PATTERN.fullmatch(conversation_id):
        return jsonify(error="Invalid conversation ID."), 400
    if provider not in {"groq", "ollama"}:
        return jsonify(error="Choose a supported model provider."), 400
    if not model_name or len(model_name) > MAX_MODEL_NAME_LENGTH:
        return jsonify(error="Enter a model name of 1–200 characters."), 400
    if not uploads or len(uploads) > MAX_UPLOAD_FILES:
        return jsonify(error=f"Choose between 1 and {MAX_UPLOAD_FILES} Python files."), 400

    file_ids = request.form.get("file_ids", "")
    try:
        parsed_ids = json.loads(file_ids)
    except (TypeError, ValueError):
        return jsonify(error="Invalid file IDs."), 400
    if (
        not isinstance(parsed_ids, list)
        or len(parsed_ids) != len(uploads)
        or any(not isinstance(file_id, str) or not _THREAD_ID_PATTERN.fullmatch(file_id) for file_id in parsed_ids)
        or len(set(parsed_ids)) != len(parsed_ids)
    ):
        return jsonify(error="Invalid file IDs."), 400

    with _conversions_lock:
        if conversation_id in _conversions or any(file_id in _file_items for file_id in parsed_ids):
            return jsonify(error="This conversion ID has already been used."), 409

    created_at = datetime.now(timezone.utc).isoformat()
    file_items = []
    saved_paths = []
    reserved_hashes: set[str] = set()
    try:
        for upload, file_id in zip(uploads, parsed_ids):
            original_name = Path(upload.filename.replace("\\", "/")).name if upload.filename else ""
            if Path(original_name).suffix.lower() not in SUPPORTED_EXTENSIONS:
                raise ValueError(f"{original_name or 'File'} is not a supported Python source file.")
            contents = upload.stream.read(MAX_FILE_SIZE_BYTES + 1)
            if len(contents) > MAX_FILE_SIZE_BYTES:
                raise ValueError(f"{original_name} exceeds the configured file size limit.")
            if not contents:
                raise ValueError(f"{original_name} is empty.")
            sha256 = hashlib.sha256(contents).hexdigest()
            with _upload_hash_lock:
                if sha256 in _upload_hashes and sha256 not in reserved_hashes and not allow_duplicate:
                    raise DuplicateExecutionError(
                        f"A conversion is already starting for {original_name}. "
                        "Wait for it to finish or explicitly choose Convert Again."
                    )
                _upload_hashes.add(sha256)
                reserved_hashes.add(sha256)
            if not allow_duplicate:
                matches = _execution_store.find_duplicates(original_name, sha256, len(contents))
                active = [
                    match for match in matches
                    if str(match["conversion_status"]).lower() in {
                        "queued", "running", "processing", "interrupted", "awaiting approval"
                    }
                ]
                if active:
                    raise DuplicateExecutionError(
                        f"A conversion is already running or resumable for {original_name}. "
                        "Resume the previous conversion or explicitly choose Convert Again."
                    )
            target = _save_upload(original_name, contents)
            saved_paths.append(target)
            initial_state = {
                "uploaded_files": [str(target)],
                "current_file": str(target),
                "rewrite_count": 0,
                "execution_logs": [],
                "revision_history": [],
                "human_feedback_history": [],
                "provider": provider,
                "model_name": model_name,
                "approval_status": "pending",
            }
            file_items.append({
                "id": file_id,
                "filename": original_name,
                "created_at": created_at,
                "provider": provider,
                "model_name": model_name,
                "sha256": sha256,
                "file_size": len(contents),
                "state": {
                    "processing_status": "queued",
                    "provider": provider,
                    "model_name": model_name,
                },
                "config": {"configurable": {"thread_id": file_id}},
                "initial_state": initial_state,
                "action_message": "",
                "action_error": "",
            })
    except DuplicateExecutionError as exc:
        for path in saved_paths:
            path.unlink(missing_ok=True)
        with _upload_hash_lock:
            for sha256 in reserved_hashes:
                _upload_hashes.discard(sha256)
        return jsonify(error=str(exc)), 409
    except (OSError, ValueError) as exc:
        for path in saved_paths:
            path.unlink(missing_ok=True)
        with _upload_hash_lock:
            for sha256 in reserved_hashes:
                _upload_hashes.discard(sha256)
        return jsonify(error=str(exc)), 400

    first_filename = file_items[0]["filename"]
    conversation_name = (
        first_filename
        if len(file_items) == 1
        else f"{first_filename} + {len(file_items) - 1} more"
    )
    conversation = {
        "id": conversation_id,
        "filename": conversation_name,
        "created_at": created_at,
        "files": file_items,
    }
    with _conversions_lock:
        _conversions[conversation_id] = conversation
        _file_items.update({item["id"]: item for item in file_items})
    _execution_store.register_conversion(
        conversation_id,
        conversation_name,
        created_at,
        file_items,
    )
    with _upload_hash_lock:
        for item in file_items:
            _upload_hashes.discard(item.get("sha256", ""))
    try:
        _executor.submit(_process_conversion, conversation_id)
    except RuntimeError as exc:
        with _conversions_lock:
            _conversions.pop(conversation_id, None)
            for item in file_items:
                _file_items.pop(item["id"], None)
        for item in file_items:
            path = Path(item["initial_state"]["current_file"])
            path.unlink(missing_ok=True)
        with _upload_hash_lock:
            for sha256 in reserved_hashes:
                _upload_hashes.discard(sha256)
        return jsonify(error=f"Could not start conversion: {exc}"), 503

    return jsonify(_serialize_conversion(conversation)), 202


@app.get("/api/conversions/<conversation_id>")
def get_conversion(conversation_id: str):
    with _conversions_lock:
        conversation = _conversions.get(conversation_id)
    if conversation is None:
        return jsonify(error="Conversion is not active on this server."), 404
    return jsonify(_serialize_conversion(conversation))


@app.get("/api/conversions")
def list_conversions():
    persistent = _execution_store.list_conversions()
    for record in persistent:
        record["files"] = [
            {
                "id": file["id"],
                "filename": file["filename"],
                "provider": "",
                "model_name": "",
                "created_at": record["created_at"],
                "state": {
                    "processing_status": file["status"].lower(),
                    "execution_trace": _execution_store.get_file_trace(file["id"]),
                },
                "action_message": "",
                "action_error": "",
            }
            for file in record["files"]
        ]
    return jsonify({"conversions": persistent})


@app.get("/api/files/<file_id>")
def get_file(file_id: str):
    if not _THREAD_ID_PATTERN.fullmatch(file_id):
        return jsonify(error="Invalid file ID."), 400
    try:
        state = _state_for_file(file_id)
    except LookupError as exc:
        return jsonify(error=str(exc)), 404
    except Exception as exc:
        return jsonify(error=f"Could not load conversion state: {exc}"), 500
    return jsonify({"id": file_id, "state": state})


@app.post("/api/files/<file_id>/resume")
def resume_file(file_id: str):
    if not _THREAD_ID_PATTERN.fullmatch(file_id):
        return jsonify(error="Invalid file ID."), 400
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify(error="Resume settings must be a JSON object."), 400
    provider = data.get("provider")
    model_name = data.get("model_name")
    if provider is not None and (
        not isinstance(provider, str) or provider.strip().lower() not in {"groq", "ollama"}
    ):
        return jsonify(error="Choose a supported model provider."), 400
    if model_name is not None and (
        not isinstance(model_name, str)
        or not model_name.strip()
        or len(model_name.strip()) > MAX_MODEL_NAME_LENGTH
    ):
        return jsonify(error="Enter a model name of 1–200 characters."), 400

    trace = _execution_store.get_file_trace(file_id)
    conversion_id = trace.get("conversion_id") or file_id
    config = {"configurable": {"thread_id": file_id, "conversion_id": conversion_id}}

    with _conversions_lock:
        item = _file_items.get(file_id)
    lock = _get_execution_lock(file_id)
    if not lock.acquire(blocking=False):
        return jsonify(error="This conversion is already running."), 409

    checkpoint_values = {}
    try:
        if trace.get("status", "").lower() in {"completed", "rejected"}:
            return jsonify(error="This workflow has already completed."), 409
        workflow = _get_workflow()
        with _workflow_call_lock:
            snapshot = workflow.get_state(config)
            if not snapshot or not snapshot.values:
                return jsonify(error="No saved conversion checkpoint exists for this file."), 404
            checkpoint_values = dict(snapshot.values)
            state_updates = {}
            if provider is not None:
                state_updates["provider"] = provider.strip().lower()
            if model_name is not None:
                state_updates["model_name"] = model_name.strip()
            if state_updates:
                workflow.update_state(config, state_updates)
                checkpoint_values.update(state_updates)
            _execution_store.update_file_status(
                file_id,
                "Running",
                {
                    "provider": state_updates.get("provider", snapshot.values.get("provider")),
                    "model_name": state_updates.get("model_name", snapshot.values.get("model_name")),
                    "processing_status": "processing",
                },
            )
        _execution_store.add_event(
            file_id,
            conversion_id,
            "workflow_lifecycle",
            0,
            "Workflow Resumed",
            checkpoint=trace.get("last_checkpoint"),
            event_type="lifecycle",
            action_details={
                "source": "manual_resume",
                "provider": provider.strip().lower() if provider else None,
                "model_name": model_name.strip() if model_name else None,
            },
        )
        with _workflow_call_lock:
            result = workflow.invoke(None, config)
    except Exception as exc:
        message = f"Could not resume conversion: {exc}"
        _execution_store.update_file_status(file_id, "Failed", {"processing_status": "error"})
        _execution_store.add_event(
            file_id,
            config["configurable"]["conversion_id"],
            "workflow_lifecycle",
            0,
            "Failed",
            error=message,
            stack_trace=__import__("traceback").format_exc(),
            event_type="lifecycle",
        )
        error_state = _public_state(checkpoint_values)
        error_state["processing_status"] = "error"
        error_state["guardrail_errors"] = [
            *error_state.get("guardrail_errors", []),
            message,
        ]
        error_state["execution_trace"] = _execution_store.get_file_trace(file_id)
        with _conversions_lock:
            if item is not None:
                item["state"] = error_state
        return jsonify(error=message, id=file_id, state=error_state), 500
    finally:
        lock.release()

    status = "Completed" if result.get("processing_status") == "saved" else "Rejected" if result.get("processing_status") == "rejected" else "Awaiting Approval" if result.get("__interrupt__") else "Interrupted"
    _execution_store.update_file_status(file_id, status, _json_safe(result), trace.get("last_checkpoint"))
    if status in {"Completed", "Rejected"}:
        _execution_store.mark_conversion_complete(conversion_id, status)
    if result.get("__interrupt__"):
        result["processing_status"] = "waiting_for_approval"
    with _conversions_lock:
        if item is not None:
            item["state"] = result
    public = _public_state(result)
    public["execution_trace"] = _execution_store.get_file_trace(file_id)
    return jsonify({"id": file_id, "state": public, "resumed": True})


@app.get("/api/files/<file_id>/call-graph.svg")
def file_call_graph(file_id: str):
    if not _THREAD_ID_PATTERN.fullmatch(file_id):
        return jsonify(error="Invalid file ID."), 400
    try:
        state = _state_for_file(file_id)
    except LookupError as exc:
        return jsonify(error=str(exc)), 404
    analysis = state.get("file_analysis") or {}
    return app.response_class(render_call_graph_svg(analysis), mimetype="image/svg+xml")


@app.post("/api/files/<file_id>/actions")
def file_action(file_id: str):
    if not _THREAD_ID_PATTERN.fullmatch(file_id):
        return jsonify(error="Invalid file ID."), 400
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify(error="Action request must be a JSON object."), 400
    action = data.get("action")
    feedback = data.get("feedback", "")
    if not isinstance(action, str) or action not in {"approve", "reject", "revise"}:
        return jsonify(error="Choose approve, reject, or revise."), 400
    if not isinstance(feedback, str):
        return jsonify(error="Revision feedback must be text."), 400
    feedback = feedback.strip()
    if action == "revise" and not feedback:
        return jsonify(error="Enter revision feedback before requesting a revision."), 400
    if len(feedback) > MAX_FEEDBACK_LENGTH:
        return jsonify(error=f"Feedback must be no more than {MAX_FEEDBACK_LENGTH} characters."), 400

    trace = _execution_store.get_file_trace(file_id)
    conversion_id = trace.get("conversion_id") or file_id
    config = {
        "configurable": {
            "thread_id": file_id,
            "conversion_id": conversion_id,
        }
    }
    with _conversions_lock:
        item = _file_items.get(file_id)
        if item is not None and not item.get("state", {}).get("__interrupt__"):
            return jsonify(error="This file is not waiting for human review."), 409

    lock = _get_execution_lock(file_id)
    if not lock.acquire(blocking=False):
        return jsonify(error="This file is already processing an action."), 409

    try:
        if item is None:
            with _workflow_call_lock:
                snapshot = _get_workflow().get_state(config)
            if not snapshot or not snapshot.values.get("__interrupt__"):
                return jsonify(error="This file is not waiting for human review."), 409
        resume_value = {"action": action}
        if feedback:
            resume_value["feedback"] = feedback
        action_started = datetime.now(timezone.utc).isoformat()
        approval_cycle_id = _execution_store.pending_approval_cycle(file_id)
        if approval_cycle_id is None:
            approval_cycle_id = uuid.uuid4().hex
            for status in ("Approval Requested", "Waiting for Approval"):
                _execution_store.add_event(
                    file_id,
                    conversion_id,
                    "approval_lifecycle",
                    0,
                    status,
                    started_at=action_started,
                    checkpoint="human_approval",
                    event_type="lifecycle",
                    action_details={
                        "approval_cycle_id": approval_cycle_id,
                        "request": "choose",
                        "review_required": True,
                        "recovered_from_checkpoint": True,
                    },
                    approval_cycle_id=approval_cycle_id,
                )
        lifecycle_status = {
            "approve": "User Approved",
            "reject": "User Rejected",
            "revise": "Revision Requested",
        }[action]
        _execution_store.add_event(
            file_id,
            conversion_id,
            "approval_lifecycle",
            0,
            lifecycle_status,
            started_at=action_started,
            checkpoint="human_approval",
            event_type="lifecycle",
            action_details={
                "action": action,
                "feedback": feedback if feedback else None,
                "approval_cycle_id": approval_cycle_id,
            },
            approval_cycle_id=approval_cycle_id,
        )
        _execution_store.add_event(
            file_id,
            conversion_id,
            "workflow_lifecycle",
            0,
            "Workflow Resumed",
            started_at=action_started,
            checkpoint="human_approval",
            event_type="lifecycle",
            action_details={
                "triggered_by": action,
                "approval_cycle_id": approval_cycle_id,
            },
            approval_cycle_id=approval_cycle_id,
        )
        with _workflow_call_lock:
            result = _invoke_workflow(
                _get_workflow(),
                Command(resume=resume_value),
                config,
            )
    except Exception as exc:
        message = f"Could not {action} this documentation: {exc}"
        with _conversions_lock:
            if item is not None:
                item["action_error"] = message
        _execution_store.update_file_status(file_id, "Failed", {"processing_status": "error"})
        _execution_store.add_event(
            file_id,
            conversion_id,
            "approval_lifecycle",
            0,
            "Failed",
            error=str(exc),
            stack_trace=__import__("traceback").format_exc(),
            event_type="lifecycle",
            action_details={"action": action, "feedback": feedback if feedback else None},
        )
        return jsonify(error=message), 500
    finally:
        lock.release()

    if action == "revise" and result.get("revision_error"):
        action_message = ""
    elif action == "revise":
        action_message = "Revision complete. Review the updated proposal below."
    elif action == "approve":
        action_message = "Approved documentation has been saved."
    else:
        action_message = "Documentation rejected; no output was saved."

    with _conversions_lock:
        if item is not None:
            item["state"] = result
            item["action_error"] = ""
            item["action_message"] = action_message
    if result.get("__interrupt__"):
        result["processing_status"] = "waiting_for_approval"
    if result.get("processing_status") == "saved":
        _execution_store.update_file_status(file_id, "Completed", _json_safe(result), "save_docs")
        _execution_store.mark_conversion_complete(conversion_id, "Completed")
    elif action == "reject":
        _execution_store.update_file_status(file_id, "Rejected", _json_safe(result), "human_approval")
        _execution_store.mark_conversion_complete(conversion_id, "Rejected")
    elif result.get("__interrupt__"):
        _execution_store.update_file_status(file_id, "Awaiting Approval", _json_safe(result), "human_approval")
    else:
        _execution_store.update_file_status(file_id, "Interrupted", _json_safe(result), "human_approval")
    public_state = _public_state(result)
    public_state["execution_trace"] = _execution_store.get_file_trace(file_id)
    return jsonify({
        "id": file_id,
        "state": public_state,
        "action_message": action_message,
        "action_error": "",
    })


@app.get("/api/files/<file_id>/download.zip")
def download_file_outputs(file_id: str):
    if not _THREAD_ID_PATTERN.fullmatch(file_id):
        return jsonify(error="Invalid file ID."), 400
    try:
        _state_for_file(file_id)
        with _conversions_lock:
            item = _file_items.get(file_id)
            raw_state = item.get("state") if item is not None else None
        if raw_state is None:
            config = {"configurable": {"thread_id": file_id}}
            with _workflow_call_lock:
                raw_state = _get_workflow().get_state(config).values
        output_paths = raw_state.get("output_paths", {})
        if not output_paths:
            return jsonify(error="No approved output is available to download."), 409

        archive_buffer = io.BytesIO()
        with zipfile.ZipFile(archive_buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for label, path in output_paths.items():
                resolved_path = Path(path).resolve()
                if not resolved_path.is_relative_to(OUTPUT_ROOT):
                    raise ValueError("Approved output path is outside the configured output directory.")
                if resolved_path.is_file():
                    archive.write(resolved_path, arcname=f"{label}/{resolved_path.name}")
        archive_buffer.seek(0)
        base_name = Path(raw_state.get("current_file", "documentation")).stem
        return send_file(
            archive_buffer,
            mimetype="application/zip",
            as_attachment=True,
            download_name=f"{base_name}_approved.zip",
        )
    except LookupError as exc:
        return jsonify(error=str(exc)), 404
    except (OSError, ValueError) as exc:
        return jsonify(error=str(exc)), 400


@app.errorhandler(RequestEntityTooLarge)
def request_too_large(_error):
    return jsonify(error="The upload exceeds the total request size limit."), 413


def main() -> None:
    try:
        workflow = _get_workflow()
        interrupted = _execution_store.interrupted_files()
        for record in interrupted:
            file_id = record["file_id"]
            config = {
                "configurable": {
                    "thread_id": file_id,
                    "conversion_id": record["conversion_id"],
                }
            }
            _execution_store.add_event(
                file_id,
                record["conversion_id"],
                "workflow",
                0,
                "Running",
                event_type="resume",
            )
            _executor.submit(
                _resume_after_restart,
                workflow,
                file_id,
                record["conversion_id"],
                config,
            )
    except Exception as exc:
        print(f"Automatic recovery could not start: {exc}", flush=True)
    port = int(os.getenv("DOCUFLOW_PORT", "8503"))
    app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False)


def _resume_after_restart(workflow, file_id: str, conversion_id: str, config: dict[str, Any]) -> None:
    lock = _get_execution_lock(file_id)
    with lock:
        try:
            with _workflow_call_lock:
                result = workflow.invoke(None, config)
            status = "Completed" if result.get("processing_status") == "saved" else "Awaiting Approval" if result.get("__interrupt__") else "Interrupted"
            _execution_store.update_file_status(file_id, status, _json_safe(result))
        except Exception as exc:
            _execution_store.update_file_status(file_id, "Failed", {"processing_status": "error"})
            _execution_store.add_event(
                file_id,
                conversion_id,
                "workflow",
                0,
                "Failed",
                error=str(exc),
                stack_trace=__import__("traceback").format_exc(),
                event_type="resume",
            )
