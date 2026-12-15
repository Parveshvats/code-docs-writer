import ast
from app.schemas.review_schema import ReviewResult, ChecklistItem


def review_documentation(source: str, documented: str, analysis: dict) -> ReviewResult:
    checklist: list[ChecklistItem] = []
    feedback: list[str] = []
    try:
        tree = ast.parse(documented)
    except SyntaxError as exc:
        return ReviewResult(passed=False, score=0, checklist=[
            ChecklistItem(item="Valid Python syntax", passed=False, feedback=str(exc))
        ], feedback=["Fix invalid Python syntax."])

    docs_by_name: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            docs_by_name[node.name] = ast.get_docstring(node, clean=True) or ""

    expected = [item["name"] for item in analysis.get("functions", [])]
    for cls in analysis.get("classes", []):
        expected.extend(f"{cls['name']}.{item['name']}" for item in cls["methods"])

    missing = [name for name in expected if "." not in name and not docs_by_name.get(name)]
    coverage = ChecklistItem(
        item="Every function is covered",
        passed=not missing,
        feedback="All discovered functions have docstrings." if not missing
        else f"Missing function documentation: {', '.join(missing)}.",
    )
    checklist.append(coverage)
    if missing:
        feedback.append(f"Add documentation for: {', '.join(missing)}.")

    has_plain_docs = bool(docs_by_name and all(len(text.strip()) > 20 for text in docs_by_name.values()))
    checklist.append(ChecklistItem(
        item="Descriptions are clear and complete",
        passed=has_plain_docs,
        feedback="Function descriptions are present." if has_plain_docs
        else "One or more function descriptions are missing or too short.",
    ))
    if not has_plain_docs:
        feedback.append("Improve short or missing function descriptions.")

    passed = all(item.passed for item in checklist)
    score = round(sum(item.passed for item in checklist) / len(checklist) * 100)
    return ReviewResult(passed=passed, score=score, checklist=checklist, feedback=feedback)
