# AI Code Documentation Writer

A modular LangGraph application that analyzes Python source files, generates docstrings and README documentation, validates source integrity with AST comparison, and pauses for human approval.

## Features

- Python `.py` and `.pyi` upload support
- AST-based function, method, import, exception, and call analysis
- Mermaid function call graphs
- Groq and Ollama provider switching
- AST source-integrity and secret guardrails
- Maximum two automatic rewrites per file
- LangGraph human interrupts for approve, reject, or revision
- Unlimited human-requested revisions with visible feedback history
- Separate approved output directories
- One conversation per upload batch, with per-file results and browser history

## Setup

Requires Python 3.11 or newer.

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
py -m pip install -e .
copy .env.example .env
```

Configure Groq:

```text
GROQ_API_KEY=your_key
GROQ_MODEL=llama-3.3-70b-versatile
LLM_PROVIDER=groq
```

For Ollama:

```text
OLLAMA_BASE_URL=http://127.0.0.1:11434
OLLAMA_MODEL=qwen2.5-coder:7b
LLM_PROVIDER=ollama
```

## Run

```powershell
py -m app.main
```

Open [http://127.0.0.1:8503](http://127.0.0.1:8503). The interface is plain HTML, CSS, and JavaScript served by a local Flask API; no Streamlit runtime or JavaScript build step is required.

Upload one or more Python files, choose a provider/model, and start processing. Each upload batch appears as one conversation in the sidebar, with results and approval controls for each file shown together. Select a batch in the sidebar to return to it. History is saved in that browser's local storage; approved output files remain on the server.

The selected provider and model are used for generation. Missing credentials, unavailable models, and invalid responses are reported instead of silently falling back to generated placeholders.

When a run starts, an ASCII execution diagram is printed in the server terminal. The UI also includes an expandable SVG workflow diagram and a download action.

## Tests

```powershell
py -m pytest
```

The normal test suite uses deterministic AST analysis and mocked or no external LLM calls.

## Output

Approved output is written below `output/`:

- `documented_source/`
- `readme/`
- `diagrams/`
- `reports/`
