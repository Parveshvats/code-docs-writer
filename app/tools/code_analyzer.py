import ast
from pathlib import Path
from typing import Any

from app.tools.read_file import read_file


def _qualified_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _qualified_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return ""


def analyze_python_source(source: str, filename: str = "<uploaded>") -> dict[str, Any]:
    tree = ast.parse(source, filename=filename)
    functions: list[dict[str, Any]] = []
    calls: list[tuple[str, str]] = []
    classes: list[dict[str, Any]] = []
    class_methods: set[ast.AST] = set()
    for item in ast.walk(tree):
        if isinstance(item, ast.ClassDef):
            class_methods.update(
                child for child in item.body
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            )

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node in class_methods:
                continue
            parents = [
                item.name for item in ast.walk(tree)
                if isinstance(item, ast.ClassDef)
            ]
            args = [arg.arg for arg in node.args.args]
            pos_defaults = [ast.unparse(value) for value in node.args.defaults]
            returns = [ast.unparse(item) for item in ast.walk(node) if isinstance(item, ast.Return) and item.value]
            raises = [
                ast.unparse(item.exc.func if isinstance(item.exc, ast.Call) else item.exc)
                for item in ast.walk(node)
                if isinstance(item, ast.Raise) and item.exc
            ]
            decorators = [_qualified_name(item) for item in node.decorator_list]
            functions.append({
                "name": node.name,
                "qualified_name": node.name,
                "lineno": node.lineno,
                "end_lineno": getattr(node, "end_lineno", node.lineno),
                "async": isinstance(node, ast.AsyncFunctionDef),
                "parameters": args,
                "defaults": pos_defaults,
                "returns": returns,
                "raises": raises,
                "decorators": decorators,
                "docstring": ast.get_docstring(node, clean=True),
                "source": ast.get_source_segment(source, node) or "",
            })
            for child in ast.walk(node):
                if isinstance(child, ast.Call):
                    target = _qualified_name(child.func)
                    if target:
                        calls.append((node.name, target))

        if isinstance(node, ast.ClassDef):
            methods = []
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    methods.append({
                        "name": item.name,
                        "qualified_name": f"{node.name}.{item.name}",
                        "lineno": item.lineno,
                        "parameters": [arg.arg for arg in item.args.args],
                        "returns": [ast.unparse(ret) for ret in ast.walk(item)
                                    if isinstance(ret, ast.Return) and ret.value],
                        "raises": [ast.unparse(exc.type) for exc in ast.walk(item)
                                   if isinstance(exc, ast.Raise) and exc.type],
                        "docstring": ast.get_docstring(item, clean=True),
                        "source": ast.get_source_segment(source, item) or "",
                        "decorators": [_qualified_name(decorator) for decorator in item.decorator_list],
                    })
            classes.append({
                "name": node.name,
                "lineno": node.lineno,
                "docstring": ast.get_docstring(node, clean=True),
                "methods": methods,
            })

    imports = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imports.append(node.module or "")

    return {
        "filename": filename,
        "line_count": len(source.splitlines()),
        "functions": functions,
        "classes": classes,
        "imports": sorted(set(imports)),
        "calls": [{"caller": caller, "callee": callee} for caller, callee in sorted(set(calls))],
    }


def read_and_analyze(file_path: str) -> dict[str, Any]:
    source = read_file(file_path)
    return analyze_python_source(source, Path(file_path).name)
