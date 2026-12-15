from app.tools.ast_validator import compare_source_asts, detect_secrets, redact_secrets


def validate_output(original_source: str, documented_source: str) -> tuple[bool, list[str], str]:
    errors: list[str] = []
    valid, ast_errors = compare_source_asts(original_source, documented_source)
    errors.extend(ast_errors)

    safe_source = documented_source
    secrets = detect_secrets(documented_source)
    if secrets:
        safe_source = redact_secrets(documented_source)
        errors.append("Sensitive values were detected and redacted from generated documentation.")

    return valid, errors, safe_source
