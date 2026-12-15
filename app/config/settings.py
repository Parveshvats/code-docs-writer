import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

WORKSPACE_ROOT = Path(os.getenv("WORKSPACE_ROOT", Path.cwd())).resolve()
OUTPUT_ROOT = Path(os.getenv("OUTPUT_ROOT", WORKSPACE_ROOT / "output")).resolve()
SUPPORTED_EXTENSIONS = {".py", ".pyi"}
MAX_FILE_SIZE_BYTES = int(os.getenv("MAX_FILE_SIZE_MB", "5")) * 1024 * 1024
MAX_REWRITE_ATTEMPTS = int(os.getenv("MAX_REWRITE_ATTEMPTS", "2"))
