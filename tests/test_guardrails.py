from app.guardrails.output_guardrail import validate_output
from app.tools.ast_validator import compare_source_asts, redact_secrets


def test_ast_integrity_accepts_docstrings():
    original = "def add(a, b):\n    return a + b\n"
    documented = 'def add(a, b):\n    """Add two values."""\n    return a + b\n'
    valid, errors = compare_source_asts(original, documented)
    assert valid
    assert not errors


def test_ast_integrity_rejects_code_change():
    original = "def add(a, b):\n    return a + b\n"
    changed = "def add(a, b):\n    return a - b\n"
    valid, errors = compare_source_asts(original, changed)
    assert not valid
    assert errors


def test_secret_redaction():
    text = "api_key=abcdefghijklmnopqrst"
    redacted = redact_secrets(text)
    assert "[REDACTED]" in redacted


def test_output_guardrail_redacts_secret_in_readme():
    original = "def run():\n    pass\n"
    documented = 'def run():\n    """token=sk-abcdefghijklmnopqrstuvwx"""\n    pass\n'
    valid, errors, safe = validate_output(original, documented)
    assert valid
    assert "[REDACTED]" in safe or "REDACTED" in safe
