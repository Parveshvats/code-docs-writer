from pathlib import Path

from app.config.settings import WORKSPACE_ROOT


def resolve_safe_path(file_path: str | Path, *, allow_output: bool = False) -> Path:
    path = Path(file_path).expanduser()
    if not path.is_absolute():
        path = WORKSPACE_ROOT / path
    resolved = path.resolve()
    if not resolved.is_relative_to(WORKSPACE_ROOT.resolve()):
        raise ValueError("Path traversal outside the workspace is not allowed.")
    return resolved


def read_file(file_path: str | Path) -> str:
    path = resolve_safe_path(file_path)
    data = path.read_text(encoding="utf-8")
    return data
