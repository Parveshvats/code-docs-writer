import re

SUSPICIOUS_PATTERNS = [
    r"(?i)ignore\s+(all\s+)?previous\s+instructions",
    r"(?i)system\s*prompt",
    r"(?i)reveal\s+(the\s+)?(api[_-]?key|token|password|secret)",
    r"(?i)\b(exec|eval)\s*\(",
]

SENSITIVE_NAMES = {
    ".env", ".env.local", "credentials", "credentials.json",
    "secrets.json", "privatekey", "id_rsa",
}


def contains_prompt_injection(text: str) -> list[str]:
    return [pattern for pattern in SUSPICIOUS_PATTERNS if re.search(pattern, text)]


def is_sensitive_filename(filename: str) -> bool:
    name = filename.lower().replace("\\", "/").rsplit("/", 1)[-1]
    return name in SENSITIVE_NAMES or name.startswith(".env") or "private_key" in name
