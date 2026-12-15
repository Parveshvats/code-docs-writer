import ast
import tokenize
from pathlib import Path

from app.config.settings import MAX_FILE_SIZE_BYTES, SUPPORTED_EXTENSIONS
from app.guardrails.security import contains_prompt_injection, is_sensitive_filename
from app.tools.read_file import resolve_safe_path


def validate_input(file_path: str, workspace_root: Path | None = None) -> tuple[bool, list[str], str]:
    errors: list[str] = []
    try:
        if workspace_root is None:
            path = resolve_safe_path(file_path)
        else:
            root = workspace_root.resolve()
            candidate = Path(file_path).expanduser()
            if not candidate.is_absolute():
                candidate = root / candidate
            path = candidate.resolve()
            if not path.is_relative_to(root):
                raise ValueError("Path traversal outside the workspace is not allowed.")
    except (ValueError, OSError) as exc:
        return False, [str(exc)], ""

    if is_sensitive_filename(path.name):
        errors.append("Sensitive configuration file is blocked.")
    if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        errors.append(f"Unsupported file extension: {path.suffix or '(none)'}.")
    if not path.is_file():
        errors.append("The uploaded file does not exist.")
        return False, errors, ""
    if path.stat().st_size > MAX_FILE_SIZE_BYTES:
        errors.append("File exceeds the configured maximum size.")
    try:
        with tokenize.open(path) as source_file:
            source = source_file.read()
    except (SyntaxError, UnicodeDecodeError) as exc:
        errors.append(f"File has an invalid Python source encoding: {exc}")
        return False, errors, ""
    except OSError as exc:
        errors.append(f"File could not be read safely: {exc}")
        return False, errors, ""

    try:
        ast.parse(source, filename=path.name)
    except SyntaxError as exc:
        location = f" on line {exc.lineno}" if exc.lineno is not None else ""
        errors.append(
            f"Could not parse this file as Python{location}: {exc.msg}. "
            "It may contain another language; only Python source is supported."
        )

    suspicious = contains_prompt_injection(source)
    if suspicious:
        errors.append("Potential prompt-injection instructions detected in uploaded source.")
    return not errors, errors, source
