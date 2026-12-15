import os
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import streamlit as st
from langgraph.types import Command
from streamlit_local_storage import LocalStorage

from app.config.settings import (
    MAX_REWRITE_ATTEMPTS,
    OUTPUT_ROOT,
    SUPPORTED_EXTENSIONS,
    WORKSPACE_ROOT,
)
from app.graph.visualization import render_call_graph_svg, render_workflow_svg
from app.graph.workflow import build_workflow, print_execution_graph
from app.ui.browser_history import (
    HISTORY_STORAGE_KEY,
    decode_history,
    encode_history,
)


@st.cache_resource
def workflow():
    return build_workflow()


def save_upload(upload) -> str:
    directory = WORKSPACE_ROOT / ".uploads"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / upload.name
    counter = 1
    while target.exists():
        target = directory / f"{target.stem}_{counter}{target.suffix}"
        counter += 1
    target.write_bytes(upload.getvalue())
    return str(target)


def make_zip(paths: dict[str, str]) -> bytes:
    destination = WORKSPACE_ROOT / ".approved_output.zip"
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for label, path in paths.items():
            if not path:
                continue
            resolved_path = Path(path).resolve()
            if not resolved_path.is_relative_to(OUTPUT_ROOT):
                raise ValueError("Approved output path is outside the configured output directory.")
            if resolved_path.is_file():
                archive.write(resolved_path, arcname=f"{label}/{resolved_path.name}")
    return destination.read_bytes()


def persist_browser_history(storage: LocalStorage) -> str | None:
    try:
        encoded, _ = encode_history(st.session_state.status)
    except (TypeError, ValueError) as exc:
        return str(exc)
    if encoded == st.session_state.get("_last_persisted_history"):
        return None

    storage.setItem(
        HISTORY_STORAGE_KEY,
        encoded,
        key=f"docuflow_history_saver_{uuid.uuid4().hex}",
    )
    st.session_state["_last_persisted_history"] = encoded
    st.session_state.pop("_history_load_error", None)
    return None


def normalize_conversations(statuses: dict[str, dict]) -> None:
    for conversation_id, item in statuses.items():
        if "files" in item:
            continue
        file_item = {
            "id": conversation_id,
            "filename": item.get("filename", "Untitled"),
            "created_at": item.get("created_at", ""),
            "state": item.get("state", {}),
            "config": item.get(
                "config",
                {"configurable": {"thread_id": conversation_id}},
            ),
            "action_message": item.get("action_message", ""),
            "action_error": item.get("action_error", ""),
        }
        if "_pending_state" in item:
            file_item["_pending_state"] = item["_pending_state"]
        item["files"] = [file_item]


def conversation_status(item: dict) -> str:
    files = item.get("files", [])
    if len(files) == 1:
        state = files[0].get("state", {})
        if state.get("__interrupt__"):
            return "awaiting approval"
        return state.get("processing_status", "unknown")

    processing = sum(
        file.get("state", {}).get("processing_status") in {"queued", "processing"}
        for file in files
    )
    awaiting = sum(bool(file.get("state", {}).get("__interrupt__")) for file in files)
    if processing:
        return f"{len(files)} files · {processing} processing"
    if awaiting:
        return f"{len(files)} files · {awaiting} awaiting approval"
    return f"{len(files)} files · complete"


def resume_workflow(compiled_workflow, item: dict, action: str, feedback: str = "") -> None:
    resume_value = {"action": action}
    if feedback:
        resume_value["feedback"] = feedback
    try:
        with st.spinner(
            "Applying revision feedback..." if action == "revise" else "Saving approved documentation..."
        ):
            result = compiled_workflow.invoke(
                Command(resume=resume_value),
                item["config"],
            )
    except Exception as exc:
        item["action_error"] = f"Could not {action} this documentation: {exc}"
        st.rerun()

    item["state"] = result
    item["action_error"] = ""
    if action == "revise" and result.get("revision_error"):
        item["action_message"] = ""
    elif action == "revise":
        item["action_message"] = "Revision complete. Review the updated proposal below."
    elif action == "approve":
        item["action_message"] = "Approved documentation has been saved."
    else:
        item["action_message"] = "Documentation rejected; no output was saved."
    st.rerun()


def render_file_result(compiled_workflow, item: dict) -> None:
    thread_id = item["id"]
    state = item["state"]
    with st.container(border=True):
        top_col, status_col = st.columns([4, 1])
        with top_col:
            st.markdown(f"**{item['filename']}**")
            st.caption(f"Status: {state.get('processing_status', 'unknown')}")
            provider = state.get("provider", item.get("provider", ""))
            model_name = state.get("model_name", item.get("model_name", ""))
            if provider or model_name:
                st.caption(f"Model: {provider} / {model_name}")
        with status_col:
            st.caption(
                f"Automatic rewrites: {state.get('rewrite_count', 0)}"
                f"/{MAX_REWRITE_ATTEMPTS}"
            )
        if state.get("guardrail_errors"):
            st.error("\n".join(state["guardrail_errors"]))
        if state.get("processing_status") in {"blocked", "guardrail_failed"}:
            st.warning(
                "Human approval is unavailable because this file did not pass "
                "input validation or source-integrity checks."
            )
        elif state.get("processing_status") == "error":
            st.warning("Processing failed before review. Check the error details and model settings.")
        if state.get("revision_error"):
            st.error(state["revision_error"])
        if item.get("action_error"):
            st.error(item["action_error"])
        if item.get("action_message"):
            st.success(item["action_message"])

        if state.get("documented_source"):
            tabs = st.tabs([
                "Documented source",
                "README",
                "Call graph",
                "Review",
                "Feedback history",
            ])
            with tabs[0]:
                st.code(state["documented_source"], language="python")
            with tabs[1]:
                st.markdown(state.get("readme_content", ""))
            with tabs[2]:
                st.iframe(
                    render_call_graph_svg(state.get("file_analysis") or {}),
                    height=420,
                    alt="Python function call graph",
                )
            with tabs[3]:
                st.json(state.get("review_result") or {})
                if state.get("revision_history"):
                    st.markdown("**Automatic rewrite attempts**")
                    for revision in state["revision_history"]:
                        with st.expander(
                            f"Automatic retry {revision['rewrite_count']} — "
                            f"{revision.get('status', 'complete')}"
                        ):
                            st.write(revision.get("feedback", ""))
                            if revision.get("error"):
                                st.error(revision["error"])
            with tabs[4]:
                feedback_history = state.get("human_feedback_history") or []
                if not feedback_history:
                    st.info("No feedback prompts have been submitted for this file.")
                for index, feedback_entry in enumerate(feedback_history, start=1):
                    st.markdown(f"**Feedback prompt {index}**")
                    st.write(feedback_entry.get("feedback", ""))
                    st.caption(f"Status: {feedback_entry.get('status', 'submitted')}")
                    if feedback_entry.get("error"):
                        st.error(feedback_entry["error"])

        if state.get("__interrupt__"):
            st.divider()
            st.markdown("**Human review**")
            st.info("Documentation is ready for your approval.")
            st.caption("Approve, reject, or request revisions as many times as needed.")
            if state.get("rewrite_count", 0) >= MAX_REWRITE_ATTEMPTS:
                st.warning(
                    "The automatic rewrite limit has been reached. You can still submit "
                    "feedback as many times as needed."
                )
            action_cols = st.columns([1.2, 1, 2.4])
            if action_cols[0].button(
                "Approve and save",
                type="primary",
                key=f"approve-{thread_id}",
            ):
                resume_workflow(compiled_workflow, item, "approve")
            if action_cols[1].button(
                "Reject",
                key=f"reject-{thread_id}",
            ):
                resume_workflow(compiled_workflow, item, "reject")
            feedback = st.text_area(
                "Revision feedback",
                key=f"feedback-{thread_id}",
                placeholder="Describe what should change in the documentation.",
            )
            if st.button(
                "Request revision",
                key=f"revise-{thread_id}",
                disabled=not feedback.strip(),
            ):
                resume_workflow(compiled_workflow, item, "revise", feedback.strip())

        if state.get("output_paths"):
            st.download_button(
                "Download approved output ZIP",
                make_zip(state["output_paths"]),
                file_name=f"{Path(item['filename']).stem}_approved.zip",
                mime="application/zip",
                key=f"download-{thread_id}",
            )


def main():
    st.set_page_config(
        page_title="DocuFlow | Code Documentation",
        page_icon="D",
        layout="wide",
        initial_sidebar_state="auto",
    )
    st.markdown(
        """
        <style>
        :root {
            --ink: #172b4d;
            --muted: #7889a6;
            --blue: #315ebd;
            --line: #e5ebf5;
            --canvas: #f4f6fb;
        }
        .stApp { background: var(--canvas); color: var(--ink); }
        [data-testid="stHeader"] { background: transparent; }
        [data-testid="stSidebar"] {
            background: #fff;
            border-right: 1px solid var(--line);
            width: 228px !important;
            min-width: 228px;
            max-width: 228px;
        }
        [data-testid="stSidebar"] > div:first-child { padding: 1.15rem 1rem; }
        [data-testid="stSidebar"] [data-testid="stVerticalBlock"] { gap: .45rem; }
        [data-testid="stSidebar"] [data-testid="stCaptionContainer"] p {
            overflow-wrap: anywhere;
            word-break: break-word;
            line-height: 1.4;
        }
        .block-container {
            max-width: 980px;
            padding: 2rem 1.35rem 4rem;
        }
        .brand {
            display: flex; align-items: center; gap: .55rem;
            margin: .05rem .1rem 1rem; color: var(--ink);
            font-size: 15px; font-weight: 750;
        }
        .brand-mark {
            display: grid; place-items: center; width: 30px; height: 30px;
            border-radius: 9px; background: #315ebd; color: white;
            font-size: 15px; font-weight: 800;
        }
        .brand small {
            display: block; margin-top: 2px; color: #8290a8;
            font-size: 7px; letter-spacing: 1px; font-weight: 700;
        }
        .side-label {
            margin: .8rem .25rem .25rem; color: #8998b0;
            font-size: 8px; letter-spacing: 1.1px; font-weight: 800;
        }
        .history-heading {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: .5rem;
        }
        .side-note { color: #8795ad; font-size: 10px; line-height: 1.5; }
        .side-footer {
            margin-top: 1.25rem;
            padding-top: .75rem;
            border-top: 1px solid #eef1f6;
            color: #8090a8;
            font-size: 9px;
        }
        .eyebrow {
            margin: 0 0 .45rem; color: #8593aa;
            font-size: 9px; letter-spacing: 1.2px; font-weight: 800;
        }
        .workspace-title {
            margin: 0; color: var(--ink); font-size: clamp(24px, 3vw, 32px);
            line-height: 1.18; letter-spacing: -.8px; font-weight: 760;
        }
        .workspace-subtitle {
            margin: .55rem 0 0; color: var(--muted);
            font-size: 11px; line-height: 1.6;
        }
        .ai-pill {
            display: inline-flex; align-items: center; gap: 6px;
            white-space: nowrap; border: 1px solid #dceee7;
            border-radius: 20px; background: #f7fcf9; color: #4a8d70;
            padding: 6px 10px; font-size: 9px; font-weight: 650;
        }
        .ai-dot { color: #47b885; font-size: 10px; }
        .section-heading {
            display: flex; align-items: center; gap: 9px;
            color: var(--ink); font-size: 12px; font-weight: 750;
        }
        .step-number {
            display: grid; place-items: center; flex: 0 0 27px; height: 27px;
            border-radius: 8px; background: #eef2ff; color: #315ebd;
            font-size: 9px; font-weight: 800;
        }
        .section-hint { margin: 3px 0 0 36px; color: var(--muted); font-size: 9px; }
        .history-count {
            float: right; border-radius: 10px; padding: 1px 6px;
            background: #f0f3f8; color: #7c8ba3; font-size: 8px;
        }
        .empty-state {
            display: flex; min-height: 125px; align-items: center;
            justify-content: center; flex-direction: column; text-align: center;
            border: 1px dashed #dfe6f1; border-radius: 12px;
            background: rgba(255,255,255,.55); color: var(--ink);
        }
        .empty-icon {
            display: grid; place-items: center; width: 30px; height: 30px;
            margin-bottom: 8px; border-radius: 9px; background: #eef2ff;
            color: #5272c7; font-size: 14px;
        }
        .empty-state strong { font-size: 10px; }
        .empty-state span { margin-top: 4px; color: var(--muted); font-size: 9px; }
        div[data-testid="stFileUploaderDropzone"] {
            border: 1px dashed #9bb2f4; border-radius: 10px;
            background: #f6f8ff; min-height: 96px;
        }
        div[data-testid="stFileUploaderDropzone"] button {
            border: 1px solid #d9e3fb; border-radius: 7px;
            color: #315ebd; background: white;
        }
        div[data-testid="stVerticalBlockBorderWrapper"] {
            border-color: var(--line); border-radius: 12px;
            box-shadow: 0 5px 16px rgba(37, 59, 97, .045);
            background: white;
        }
        .stButton > button, .stDownloadButton > button {
            border-radius: 7px; font-size: 10px; font-weight: 650;
        }
        .stButton > button[kind="primary"] {
            border-color: #315ebd; background: #315ebd;
        }
        [data-testid="stMetric"] {
            border: 1px solid var(--line); border-radius: 10px;
            background: white; padding: 10px 12px;
        }
        [data-testid="stMetricLabel"] { color: var(--muted); font-size: 9px; }
        [data-testid="stMetricValue"] { color: var(--ink); font-size: 20px; }
        @media (max-width: 900px) {
            [data-testid="stSidebar"] {
                width: min(228px, 78vw) !important;
                min-width: min(228px, 78vw);
                max-width: min(228px, 78vw);
            }
            .block-container { padding: 1.5rem 1rem 3rem; }
            .workspace-title { font-size: clamp(22px, 4vw, 29px); }
        }
        @media (max-width: 600px) {
            .block-container { padding: 1.1rem .75rem 2rem; }
            .workspace-title { font-size: 23px; }
            .workspace-subtitle { font-size: 10px; }
            .ai-pill { font-size: 8px; padding: 5px 7px; }
            [data-testid="stSidebar"] > div:first-child { padding: .9rem .75rem; }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

    storage = LocalStorage(key="docuflow_history_loader")
    if "status" not in st.session_state:
        st.session_state.status = {}
    if "upload_widget_version" not in st.session_state:
        st.session_state.upload_widget_version = 0
    if "_pending_conversion_ids" not in st.session_state:
        st.session_state["_pending_conversion_ids"] = []
    normalize_conversations(st.session_state.status)
    st.session_state["_pending_conversion_ids"] = [
        {"conversation_id": thread_id, "file_id": thread_id}
        if isinstance(thread_id, str)
        else thread_id
        for thread_id in st.session_state["_pending_conversion_ids"]
    ]
    conversions_running = bool(st.session_state["_pending_conversion_ids"])
    if not st.session_state.get("_browser_history_loaded"):
        stored_history = storage.getItem(HISTORY_STORAGE_KEY)
        try:
            st.session_state.status = decode_history(stored_history)
        except ValueError as exc:
            st.session_state.status = {}
            st.session_state["_history_load_error"] = str(exc)
            st.session_state["_last_persisted_history"] = encode_history({})[0]
        else:
            st.session_state["_last_persisted_history"] = stored_history
            if st.session_state.status:
                latest_id = max(
                    st.session_state.status,
                    key=lambda key: st.session_state.status[key].get("created_at", ""),
                )
                st.session_state["active_conversion_id"] = latest_id
        st.session_state["_browser_history_loaded"] = True

    with st.sidebar:
        st.markdown(
            '<div class="brand"><div class="brand-mark">D</div>'
            '<div>DocuFlow<small>CODE DOCUMENTATION</small></div></div>',
            unsafe_allow_html=True,
        )
        if st.button(
            "+  New conversion",
            type="primary",
            use_container_width=True,
            disabled=conversions_running,
        ):
            st.session_state["active_conversion_id"] = None
            st.session_state.upload_widget_version += 1
            st.rerun()

        st.markdown('<div class="side-label">WORKSPACE</div>', unsafe_allow_html=True)
        st.button("▤  Documentation", use_container_width=True)
        with st.expander("Model settings"):
            env_provider = os.getenv("LLM_PROVIDER", "groq").lower()
            provider = st.selectbox(
                "LLM provider",
                ["groq", "ollama"],
                index=0 if env_provider == "groq" else 1,
                key="conversion_provider",
            )
            model_name = st.text_input(
                "Model",
                os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
                if provider == "groq"
                else os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b"),
                key=f"conversion_model_{provider}",
            )
        st.markdown(
            '<div class="side-label history-heading"><span>CONVERSION HISTORY</span>'
            f'<span class="history-count">{len(st.session_state.status)}</span></div>',
            unsafe_allow_html=True,
        )
        if st.session_state.get("_history_load_error"):
            st.warning(st.session_state["_history_load_error"])
        if st.session_state.get("_history_storage_error"):
            st.warning(st.session_state["_history_storage_error"])
        if st.session_state.status:
            active_id = st.session_state.get("active_conversion_id")
            for thread_id, entry in sorted(
                st.session_state.status.items(),
                key=lambda pair: pair[1].get("created_at", ""),
                reverse=True,
            ):
                history_button, delete_button = st.columns([5, 1])
                filename = entry.get("filename", "Untitled")
                label = filename if len(filename) <= 23 else filename[:20] + "..."
                if history_button.button(
                    label,
                    key=f"history-{thread_id}",
                    type="primary" if thread_id == active_id else "secondary",
                    use_container_width=True,
                    help=filename,
                    disabled=conversions_running,
                ):
                    st.session_state["active_conversion_id"] = thread_id
                    st.rerun()
                if delete_button.button(
                    "×",
                    key=f"delete-history-{thread_id}",
                    help="Remove this conversion from browser history.",
                    disabled=conversions_running,
                ):
                    del st.session_state.status[thread_id]
                    if st.session_state.get("active_conversion_id") == thread_id:
                        st.session_state["active_conversion_id"] = None
                    st.session_state["_history_storage_error"] = persist_browser_history(storage)
                    st.rerun()
                st.caption(
                    f"{conversation_status(entry)} · "
                    f"{entry.get('created_at', '')[:10]}"
                )
        else:
            st.markdown(
                '<div class="side-note">Your recent conversions will appear here '
                "and stay saved in this browser.</div>",
                unsafe_allow_html=True,
            )

        st.markdown(
            '<div class="side-footer">● &nbsp; Saved in this browser</div>',
            unsafe_allow_html=True,
        )

    header, badge = st.columns([5, 1.2], vertical_alignment="center")
    with header:
        st.markdown(
            '<p class="eyebrow">DOCUMENTATION WORKSPACE</p>'
            '<h1 class="workspace-title">Turn your code into clear documentation</h1>'
            '<p class="workspace-subtitle">Upload source files, review the AI-generated '
            "documentation, and save only what you approve.</p>",
            unsafe_allow_html=True,
        )
    with badge:
        st.markdown(
            '<div style="text-align:right"><span class="ai-pill">'
            '<span class="ai-dot">●</span> AI review enabled</span></div>',
            unsafe_allow_html=True,
        )

    start_conversion = False
    selected = []
    if st.session_state.get("active_conversion_id") is None:
        with st.container(border=True):
            st.markdown(
                '<div class="section-heading"><span class="step-number">01</span>'
                "<span>Start a conversion</span></div>"
                '<div class="section-hint">Choose source files to document.</div>',
                unsafe_allow_html=True,
            )
            uploads = st.file_uploader(
                "Choose files or drag them here",
                type=[item.lstrip(".") for item in SUPPORTED_EXTENSIONS],
                accept_multiple_files=True,
                help="Python source files only (.py and .pyi).",
                label_visibility="collapsed",
                key=f"source_upload_{st.session_state.upload_widget_version}",
            )
            selected = uploads or []
            if selected:
                st.caption("Selected files: " + " · ".join(
                    f"{upload.name} ({upload.size / 1024:.1f} KB)" for upload in selected
                ))
            else:
                st.caption("No files selected")

            action_col, _ = st.columns([1.2, 4])
            with action_col:
                start_conversion = st.button(
                    "Generate documentation  →",
                    type="primary",
                    use_container_width=True,
                    disabled=not selected,
                )

    compiled_workflow = workflow()
    with st.expander("View the documentation workflow"):
        st.iframe(
            render_workflow_svg(),
            height=800,
            alt="Code documentation workflow diagram",
        )
        with st.container():
            st.download_button(
                "Download workflow SVG",
                render_workflow_svg(),
                file_name="documentation_workflow.svg",
                mime="image/svg+xml",
            )

    if start_conversion:
        conversation_id = uuid.uuid4().hex
        created_at = datetime.now(timezone.utc).isoformat()
        file_items = []
        pending_files = []
        for index, upload in enumerate(selected):
            path = save_upload(upload)
            file_id = uuid.uuid4().hex
            config = {"configurable": {"thread_id": file_id}}
            initial_state = {
                "uploaded_files": [path],
                "current_file": path,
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
                "filename": upload.name,
                "created_at": created_at,
                "provider": provider,
                "model_name": model_name,
                "state": {
                    "processing_status": "processing" if index == 0 else "queued",
                },
                "config": config,
                "_pending_state": initial_state,
                "action_error": "",
                "action_message": "",
            })
            pending_files.append({
                "conversation_id": conversation_id,
                "file_id": file_id,
            })
        first_filename = selected[0].name
        conversation_name = (
            first_filename
            if len(selected) == 1
            else f"{first_filename} + {len(selected) - 1} more"
        )
        st.session_state.status[conversation_id] = {
            "filename": conversation_name,
            "created_at": created_at,
            "files": file_items,
        }
        st.session_state["_pending_conversion_ids"].extend(pending_files)
        st.session_state["active_conversion_id"] = conversation_id
        st.session_state.upload_widget_version += 1
        st.session_state["_history_storage_error"] = persist_browser_history(storage)
        st.rerun()

    pending_ids = st.session_state["_pending_conversion_ids"]
    if pending_ids:
        print_execution_graph(compiled_workflow)
        for pending_file in list(pending_ids):
            conversation = st.session_state.status[pending_file["conversation_id"]]
            file_item = next(
                file
                for file in conversation["files"]
                if file["id"] == pending_file["file_id"]
            )
            initial_state = file_item.pop("_pending_state")
            file_item["state"] = {"processing_status": "processing"}
            st.session_state["_history_storage_error"] = persist_browser_history(storage)
            try:
                with st.spinner(f"Processing {file_item['filename']}"):
                    result = compiled_workflow.invoke(initial_state, file_item["config"])
            except Exception as exc:
                file_item["state"] = {
                    "processing_status": "error",
                    "guardrail_errors": [f"Processing failed: {exc}"],
                }
            else:
                file_item["state"] = result
            pending_ids.remove(pending_file)
            st.session_state["_history_storage_error"] = persist_browser_history(storage)
        st.rerun()

    statuses = st.session_state.status
    st.session_state["_history_storage_error"] = persist_browser_history(storage)
    if st.session_state.get("_history_storage_error"):
        st.warning(st.session_state["_history_storage_error"])

    st.markdown(
        '<p class="eyebrow" style="margin-top:1.55rem">YOUR CONVERSION</p>'
        '<h3 style="margin:0 0 .7rem;color:#172b4d;font-size:16px">'
        "Review your documentation</h3>",
        unsafe_allow_html=True,
    )
    active_id = st.session_state.get("active_conversion_id")
    if active_id not in statuses:
        st.session_state["active_conversion_id"] = None
        st.markdown(
            '<div class="empty-state"><div class="empty-icon">↗</div>'
            "<strong>Select a conversion from history or upload source files</strong>"
            "<span>Each upload batch opens one conversation containing all selected files.</span>"
            "</div>",
            unsafe_allow_html=True,
        )
    else:
        item = statuses[active_id]
        for file_item in item["files"]:
            render_file_result(compiled_workflow, file_item)


if __name__ == "__main__":
    main()
