import json

import pytest

from app.agents import documentation_agent
from app.agents.documentation_agent import DocumentationGenerationError


def test_generation_uses_the_selected_provider_and_model(monkeypatch):
    selected = {}
    response = {
        "documented_source": 'def f():\n    """Documented."""\n',
        "readme_content": "# Generated",
        "call_graph_mermaid": "flowchart TD",
    }

    class FakeModel:
        def invoke(self, prompt):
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
