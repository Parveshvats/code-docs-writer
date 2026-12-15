from pathlib import Path

from app.tools.code_analyzer import analyze_python_source
from app.tools.call_graph import build_mermaid_call_graph


def test_analyzer_extracts_functions_methods_calls():
    source = """def inner(x):\n    return x\n\ndef outer(x):\n    return inner(x)\n\nclass Example:\n    def method(self):\n        return 1\n"""
    result = analyze_python_source(source, "example.py")
    assert {item["name"] for item in result["functions"]} == {"inner", "outer"}
    assert result["classes"][0]["methods"][0]["name"] == "method"
    assert any(call["caller"] == "outer" and "inner" in call["callee"] for call in result["calls"])
    assert "outer" in build_mermaid_call_graph(result)
