import ast
import re
from typing import Iterable


def ast_without_docstrings(source: str, filename: str = "<source>") -> ast.AST:
    tree = ast.parse(source, filename=filename)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr):
                value = body[0].value
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    body.pop(0)
    return tree


def compare_source_asts(original: str, documented: str) -> tuple[bool, list[str]]:
    try:
        original_tree = ast_without_docstrings(original)
        documented_tree = ast_without_docstrings(documented)
    except SyntaxError as exc:
        return False, [f"Generated source is not valid Python: {exc.msg}"]

    original_dump = ast.dump(original_tree, include_attributes=False)
    documented_dump = ast.dump(documented_tree, include_attributes=False)
    if original_dump == documented_dump:
        return True, []
    return False, ["Executable AST changed: only docstring additions or replacements are permitted."]


def detect_secrets(text: str) -> list[str]:
    patterns = [
        r"(?i)(api[_-]?key|token|password|secret)\s*[:=]\s*[^\s,'\"]{8,}",
        r"\bAKIA[0-9A-Z]{16}\b",
        r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9]{20,})\b",
        r"\b(?:[A-Za-z0-9+/]{32,}={0,2})\b",
    ]
    found: list[str] = []
    for pattern in patterns:
        found.extend(re.findall(pattern, text))
    return list(dict.fromkeys(str(item) for item in found))


def redact_secrets(text: str) -> str:
    text = re.sub(
        r"(?i)((api[_-]?key|token|password|secret)\s*[:=]\s*)([^\s,'\"]{8,})",
        r"\1[REDACTED]",
        text,
    )
    text = re.sub(r"\bAKIA[0-9A-Z]{16}\b", "[REDACTED]", text)
    text = re.sub(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9]{20,})\b", "[REDACTED]", text)
    return text
