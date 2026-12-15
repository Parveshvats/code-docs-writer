from pathlib import Path

from app.config.settings import MAX_FILE_SIZE_BYTES, SUPPORTED_EXTENSIONS
from app.guardrails.security import contains_prompt_injection, is_sensitive_filename
from app.tools.read_file import resolve_safe_path


def validate_input(file_path: str, workspace_root: Path | None = None) -> tuple[bool, list[str], str]:
    errors: list[str] = []
    try:
        path = resolve_safe_path(file_path)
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
        source = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        errors.append("File must contain valid UTF-8 text.")
        return False, errors, ""
    except OSError as exc:
        errors.append(f"File could not be read safely: {exc}")
        return False, errors, ""

    suspicious = contains_prompt_injection(source)
    if suspicious:
        errors.append("Potential prompt-injection instructions detected in uploaded source.")
    return not errors, errors, source
