# Design

## Architecture

The application uses LangGraph for explicit graph routing and a separate tool, agent, guardrail, schema, and browser UI layer.

- `app/tools` safely reads and statically analyzes Python.
- `app/agents` generates and reviews documentation.
- `app/guardrails` validates input and output.
- `app/graph` owns workflow state, routing, and interrupts.
- `app/api.py` serves the same-origin Flask API and coordinates background conversions.
- `app/web` contains the plain HTML, CSS, and JavaScript interface.

## State

`DocumentationState` tracks the original and generated source, AST analysis, README, review, rewrite count, human decision, guardrail status, output paths, logs, and revision history. Each uploaded file is processed with an independent thread ID and rewrite count.

## Execution Graph

```mermaid
flowchart TD
    START --> input_guardrail
    input_guardrail -->|safe| read_and_analyze
    input_guardrail -->|unsafe| END
    read_and_analyze --> write_docs
    write_docs --> output_guardrail
    output_guardrail -->|passed| review_docs
    output_guardrail -->|failed and rewrites remain| rewrite_docs
    output_guardrail -->|retry limit reached| END
    review_docs -->|pass or exhausted| human_approval
    review_docs -->|fail and rewrites remain| rewrite_docs
    rewrite_docs --> output_guardrail
    human_approval -->|approve| save_docs
    human_approval -->|request revision| rewrite_docs
    human_approval -->|reject| END
    save_docs --> END
```

## Human Approval

The `human_approval` node calls LangGraph `interrupt()`. A stable `thread_id` allows approval or feedback to resume the exact paused execution. Automatic rewrites are bounded; human revisions remain unlimited and return through output guardrails and review.

The UI keeps approve/reject/revision controls visible below the preview tabs. Revision errors are stored in state and shown with the prior valid proposal still available for approval or rejection. The retry router and UI both enforce the shared per-file revision limit.

## Workflow Diagram Rendering

The workflow expander and per-file call graph display self-contained SVGs, with no external diagram service. Starting a conversion prints LangGraph's ASCII diagram to the application server terminal using the `grandalf` layout dependency.

## Guardrails

Input validation checks extension, size, workspace containment, sensitive filenames, and prompt-injection patterns. Output validation reparses Python and compares normalized AST dumps while excluding docstrings. It rejects executable changes and redacts detected secret values.

## Implemented Function Call Diagram

```mermaid
flowchart TD
    UI[JavaScript browser UI] --> API[Flask API]
    API --> WF[build_workflow]
    WF --> IG[input_guardrail]
    IG --> RV[resolve_safe_path]
    IG --> VI[validate_input]
    WF --> RA[read_and_analyze]
    RA --> AP[analyze_python_source]
    RA --> CG[build_mermaid_call_graph]
    WF --> WD[write_docs]
    WD --> GD[generate_documentation]
    GD --> GL[get_llm]
    WF --> OG[output_guardrail]
    OG --> AV[validate_output]
    AV --> AST[compare_source_asts]
    WF --> RD[review_docs]
    RD --> RR[review_documentation]
    WF --> RW[rewrite_docs]
    RW --> RE[revise_documentation]
    WF --> HA[human_approval]
    WF --> SD[save_docs]
    SD --> SF[save_file]
```

## LLM Switching

`app/config/llm_config.py` contains the only LLM factory. Groq and Ollama initialization is centralized. Agent nodes receive provider and model selections through state.

The documentation prompt limits `documented_source` to concise docstrings and preserves existing ones unless feedback asks to revise them. README and call-graph content are returned separately.
