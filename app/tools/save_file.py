from pathlib import Path

from app.config.settings import OUTPUT_ROOT


def collision_safe_path(directory: Path, filename: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    candidate = directory / filename
    counter = 1
    while candidate.exists():
        stem = candidate.stem
        suffix = candidate.suffix
        candidate = directory / f"{stem}_{counter}{suffix}"
        counter += 1
    return candidate


def save_file(file_path: str | Path, content: str) -> str:
    path = Path(file_path)
    if not path.is_absolute():
        path = OUTPUT_ROOT / path
    path = path.resolve()
    if not path.is_relative_to(OUTPUT_ROOT.resolve()):
        raise ValueError("Output path must be inside the configured output directory.")
    path.parent.mkdir(parents=True, exist_ok=True)
    safe = collision_safe_path(path.parent, path.name)
    safe.write_text(content, encoding="utf-8")
    return str(safe)
