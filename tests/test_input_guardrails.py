from app.guardrails.input_guardrail import validate_input
from app.guardrails.security import is_sensitive_filename
from app.tools.save_file import collision_safe_path
from tempfile import TemporaryDirectory
from pathlib import Path


def test_unsupported_extension_rejected():
    safe, errors, _ = validate_input("README.md")
    assert not safe
    assert any("Unsupported" in error for error in errors)


def test_sensitive_filename_rejected():
    assert is_sensitive_filename(".env")
    assert is_sensitive_filename("private_key.pem")
    assert not is_sensitive_filename("main.py")


def test_collision_safe_output_filename():
    with TemporaryDirectory() as directory:
        first = Path(directory) / "report.txt"
        first.write_text("existing", encoding="utf-8")
        safe = collision_safe_path(Path(directory), "report.txt")
        assert safe.name == "report_1.txt"
