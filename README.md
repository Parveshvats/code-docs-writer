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
- Separate approved output directories
- Per-file conversion pages with history saved in the current browser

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
streamlit run app/ui/streamlit_app.py
```

Upload one or more Python files, choose a provider/model, start processing, review each file on its own page, and approve, reject, or request revision. Select a file in the sidebar to return to its conversion. History is saved in that browser's local storage; approved output files remain on the server.

When a run starts, an ASCII execution diagram is printed in the Streamlit server terminal. The UI also includes an expandable SVG workflow diagram and a download action.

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
