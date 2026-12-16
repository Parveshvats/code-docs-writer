import json

import pytest

from app.agents import documentation_agent
from app.agents.documentation_agent import DocumentationGenerationError
from app.config.llm_config import get_llm


VALID_RESPONSE = {
    "documented_source": 'def f():\n    """Documented."""\n',
    "readme_content": "# Generated",
    "call_graph_mermaid": "flowchart TD",
}


def generate_from_content(monkeypatch, content):
    class FakeModel:
        def invoke(self, _prompt):
            return type("Response", (), {"content": content})()

    monkeypatch.setattr(
        documentation_agent,
        "get_llm",
        lambda _provider, _model_name: FakeModel(),
    )
    return documentation_agent.generate_documentation(
        "def f():\n    pass\n",
        {"functions": []},
        provider="ollama",
        model_name="selected-model",
    )


def test_generation_uses_the_selected_provider_and_model(monkeypatch):
    selected = {}
    invoked_prompts = []
    response = {
        "documented_source": 'def f():\n    """Documented."""\n',
        "readme_content": "# Generated",
        "call_graph_mermaid": "flowchart TD",
    }

    class FakeModel:
        def invoke(self, prompt):
            invoked_prompts.append(prompt)
            return type("Response", (), {"content": json.dumps(response)})()

    def fake_get_llm(provider, model_name):
        selected["provider"] = provider
        selected["model_name"] = model_name
        return FakeModel()

    monkeypatch.setattr(documentation_agent, "get_llm", fake_get_llm)

    result = documentation_agent.generate_documentation(
        "def f():\n    pass\n",
        {"functions": []},
        provider="ollama",
        model_name="selected-model",
    )

    assert selected == {"provider": "ollama", "model_name": "selected-model"}
    assert result == (
        response["documented_source"],
        response["readme_content"],
        response["call_graph_mermaid"],
    )
    prompt = invoked_prompts[0]
    assert "add concise, accurate docstrings only where documentation is missing" in prompt
    assert "Preserve existing docstrings verbatim" in prompt
    assert "Do not add comments, examples" in prompt
    assert "Put README and call-graph content only in their respective JSON fields" in prompt


def test_generation_extracts_json_followed_by_trailing_commentary(monkeypatch):
    content = json.dumps(VALID_RESPONSE) + "\nThe documentation is complete."

    assert generate_from_content(monkeypatch, content) == (
        VALID_RESPONSE["documented_source"],
        VALID_RESPONSE["readme_content"],
        VALID_RESPONSE["call_graph_mermaid"],
    )


def test_generation_extracts_json_from_fenced_block_with_surrounding_text(monkeypatch):
    content = (
        "Here is the requested result:\n"
        f"```json\n{json.dumps(VALID_RESPONSE)}\n```\n"
        "Let me know if you need anything else."
    )

    assert generate_from_content(monkeypatch, content) == (
        VALID_RESPONSE["documented_source"],
        VALID_RESPONSE["readme_content"],
        VALID_RESPONSE["call_graph_mermaid"],
    )


def test_generation_selects_first_required_object_from_multiple_json_blocks(monkeypatch):
    content = (
        'Status: {"phase":"complete"}\n'
        f"{json.dumps(VALID_RESPONSE)}\n"
        '{"extra":"trailing JSON"}'
    )

    assert generate_from_content(monkeypatch, content) == (
        VALID_RESPONSE["documented_source"],
        VALID_RESPONSE["readme_content"],
        VALID_RESPONSE["call_graph_mermaid"],
    )


def test_generation_joins_text_content_blocks(monkeypatch):
    content = [
        {"type": "text", "text": "Result:\n"},
        {"type": "text", "text": f"```json\n{json.dumps(VALID_RESPONSE)}\n```"},
    ]

    assert generate_from_content(monkeypatch, content) == (
        VALID_RESPONSE["documented_source"],
        VALID_RESPONSE["readme_content"],
        VALID_RESPONSE["call_graph_mermaid"],
    )


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ('{"documented_source":"source"}', "missing required keys"),
        (
            json.dumps({**VALID_RESPONSE, "readme_content": None}),
            "values must be strings",
        ),
        ("not JSON", "no valid JSON object was found"),
    ],
)
def test_generation_rejects_missing_fields_or_invalid_json(monkeypatch, content, message):
    with pytest.raises(DocumentationGenerationError, match=message):
        generate_from_content(monkeypatch, content)


def test_ollama_requests_json_format(monkeypatch):
    captured = {}

    def fake_chat_ollama(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr("langchain_ollama.ChatOllama", fake_chat_ollama)

    get_llm("ollama", "selected-model")

    assert captured["model"] == "selected-model"
    assert captured["format"] == "json"


def test_generation_surfaces_model_errors_instead_of_using_fallback(monkeypatch):
    def unavailable_model(provider, model_name):
        raise RuntimeError("model is unavailable")

    monkeypatch.setattr(documentation_agent, "get_llm", unavailable_model)

    with pytest.raises(
        DocumentationGenerationError,
        match="ollama/selected-model: model is unavailable",
    ):
        documentation_agent.generate_documentation(
            "def f():\n    pass\n",
            {"functions": []},
            provider="ollama",
            model_name="selected-model",
        )
