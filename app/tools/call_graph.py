def build_mermaid_call_graph(analysis: dict) -> str:
    lines = ["flowchart TD"]
    functions = {item["name"] for item in analysis.get("functions", [])}
    for name in sorted(functions):
        lines.append(f'    {name}["{name}()"]')

    for call in analysis.get("calls", []):
        caller = call["caller"]
        callee = call["callee"].split(".")[-1]
        if caller in functions:
            safe_callee = callee.replace("-", "_")
            lines.append(f'    {caller} --> {safe_callee}["{callee}()"]')

    if len(lines) == 1:
        lines.append('    none["No function calls found"]')
    return "\n".join(lines)
