from typing import TypedDict, Optional, Any


class DocumentationState(TypedDict, total=False):
    uploaded_files: list[str]
    current_file: str
    original_source: str
    documented_source: str
    file_analysis: dict[str, Any]
    function_metadata: list[dict[str, Any]]
    function_call_graph: str
    readme_content: str
    review_result: Optional[dict[str, Any]]
    review_feedback: list[str]
    rewrite_count: int
    human_feedback: str
    human_feedback_history: list[dict[str, Any]]
    approval_status: str
    source_integrity_status: str
    guardrail_errors: list[str]
    processing_status: str
    output_paths: dict[str, str]
    execution_logs: list[str]
    revision_history: list[dict[str, Any]]
    revision_error: str
    provider: str
    model_name: Optional[str]
