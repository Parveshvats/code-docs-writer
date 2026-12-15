from collections import defaultdict, deque
from html import escape


def render_workflow_svg() -> str:
    """Render the workflow as a self-contained SVG diagram."""
    return """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 760"
    role="img" aria-label="Code documentation workflow diagram" width="100%">
    <defs>
      <marker id="arrow" markerWidth="8" markerHeight="8" refX="6" refY="4"
        orient="auto" markerUnits="strokeWidth">
        <path d="M0,0 L0,8 L7,4 z" fill="#7890b8"/>
      </marker>
      <style>
        text { font-family: Inter, Segoe UI, sans-serif; fill: #243858; }
        .edge { fill: none; stroke: #91a2bf; stroke-width: 1.8;
          marker-end: url(#arrow); }
        .conditional { stroke-dasharray: 5 4; }
        .node { fill: #fff; stroke: #dce5f2; stroke-width: 1.5; }
        .start { fill: #eef4ff; stroke: #b7caf3; }
        .rewrite { fill: #fff9ed; stroke: #f0d7a4; }
        .save { fill: #effaf4; stroke: #bfe7ce; }
        .stop { fill: #f7f8fb; stroke: #dce2ec; }
        .label { font-size: 13px; font-weight: 650; }
        .route { font-size: 10px; font-weight: 600; fill: #7284a0; }
        .caption { font-size: 10px; fill: #8492a8; }
      </style>
    </defs>
    <rect width="1000" height="760" rx="14" fill="#fbfcff"/>

    <path class="edge" d="M475 62 V84"/>
    <path class="edge" d="M475 132 V164"/>
    <path class="edge" d="M475 212 V244"/>
    <path class="edge" d="M475 292 V324"/>
    <path class="edge" d="M475 372 V404"/>
    <path class="edge" d="M475 452 V499"/>
    <path class="edge" d="M475 547 V609"/>
    <path class="edge conditional" d="M580 428 H664"/>
    <path class="edge conditional" d="M767 404 V300 H610 V348 H580"/>
    <path class="edge conditional" d="M580 523 H664"/>
    <path class="edge conditional" d="M767 547 V575 H610 V523 H580"/>
    <path class="edge conditional" d="M871 523 H940 V348 H580"/>
    <path class="edge conditional" d="M580 348 H625 V428 H664"/>
    <path class="edge conditional" d="M370 108 H298 V628 H235"/>
    <path class="edge conditional" d="M370 348 H282 V638 H235"/>
    <path class="edge conditional" d="M370 523 H266 V648 H235"/>
    <path class="edge" d="M370 633 H235"/>

    <text class="route" x="486" y="151">safe</text>
    <text class="route" x="610" y="418">automatic retry</text>
    <text class="route" x="665" y="291">revalidate</text>
    <text class="route" x="600" y="513">human feedback</text>
    <text class="route" x="802" y="570">revision failed</text>
    <text class="route" x="888" y="340">revision complete</text>
    <text class="route" x="486" y="477">pass / auto limit reached</text>
    <text class="route" x="245" y="101">unsafe</text>
    <text class="route" x="587" y="337">invalid output retry</text>
    <text class="route" x="247" y="337">retry limit reached</text>
    <text class="route" x="269" y="513">reject</text>
    <text class="route" x="486" y="582">approve</text>

    <rect class="node start" x="405" y="20" width="140" height="42" rx="12"/>
    <text class="label" x="475" y="46" text-anchor="middle">START</text>
    <rect class="node" x="370" y="84" width="210" height="48" rx="11"/>
    <text class="label" x="475" y="113" text-anchor="middle">Input guardrail</text>
    <rect class="node" x="370" y="164" width="210" height="48" rx="11"/>
    <text class="label" x="475" y="193" text-anchor="middle">Read and analyze</text>
    <rect class="node" x="370" y="244" width="210" height="48" rx="11"/>
    <text class="label" x="475" y="273" text-anchor="middle">Write documentation</text>
    <rect class="node" x="370" y="324" width="210" height="48" rx="11"/>
    <text class="label" x="475" y="353" text-anchor="middle">Output guardrail</text>
    <rect class="node" x="370" y="404" width="210" height="48" rx="11"/>
    <text class="label" x="475" y="433" text-anchor="middle">Review documentation</text>
    <rect class="node rewrite" x="664" y="404" width="207" height="48" rx="11"/>
    <text class="label" x="767" y="433" text-anchor="middle">Automatic rewrite</text>
    <rect class="node" x="370" y="499" width="210" height="48" rx="11"/>
    <text class="label" x="475" y="528" text-anchor="middle">Human approval</text>
    <rect class="node rewrite" x="664" y="499" width="207" height="48" rx="11"/>
    <text class="label" x="767" y="528" text-anchor="middle">Apply human feedback</text>
    <rect class="node save" x="370" y="609" width="210" height="48" rx="11"/>
    <text class="label" x="475" y="638" text-anchor="middle">Save approved files</text>
    <rect class="node stop" x="65" y="609" width="170" height="48" rx="11"/>
    <text class="label" x="150" y="638" text-anchor="middle">END</text>
    <text class="caption" x="370" y="730">Automatic retries are capped; human feedback revisions are unlimited and return through validation.</text>
    </svg>"""


def render_call_graph_svg(analysis: dict) -> str:
    """Render statically resolved internal calls as a self-contained SVG."""
    names = [item["name"] for item in analysis.get("functions", [])]
    names.extend(
        f"{class_info['name']}.{method['name']}"
        for class_info in analysis.get("classes", [])
        for method in class_info.get("methods", [])
    )
    names = list(dict.fromkeys(names))
    if not names:
        return """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 160"
          role="img" aria-label="Function call graph" width="100%">
          <rect width="640" height="160" rx="12" fill="#fbfcff"/>
          <text x="320" y="85" text-anchor="middle" fill="#7889a6"
            font-family="Segoe UI, sans-serif" font-size="14">No functions found</text>
        </svg>"""

    by_short_name: dict[str, list[str]] = defaultdict(list)
    for name in names:
        by_short_name[name.rsplit(".", 1)[-1]].append(name)

    edges: set[tuple[str, str]] = set()
    for call in analysis.get("calls", []):
        caller_candidates = by_short_name.get(call["caller"].rsplit(".", 1)[-1], [])
        callee_candidates = by_short_name.get(call["callee"].rsplit(".", 1)[-1], [])
        if len(caller_candidates) == 1 and len(callee_candidates) == 1:
            edges.add((caller_candidates[0], callee_candidates[0]))

    children: dict[str, set[str]] = defaultdict(set)
    indegree = {name: 0 for name in names}
    for caller, callee in edges:
        if callee not in children[caller]:
            children[caller].add(callee)
            indegree[callee] += 1

    depths: dict[str, int] = {}
    queue = deque((name, 0) for name in names if indegree[name] == 0)
    while queue:
        name, depth = queue.popleft()
        if name in depths:
            continue
        depths[name] = depth
        queue.extend((child, depth + 1) for child in children[name])
    for name in names:
        depths.setdefault(name, 0)

    columns: dict[int, list[str]] = defaultdict(list)
    for name in names:
        columns[depths[name]].append(name)
    width = max(680, (max(depths.values()) + 1) * 245 + 100)
    height = max(190, max(map(len, columns.values())) * 82 + 90)
    positions: dict[str, tuple[int, int]] = {}
    for depth, column in columns.items():
        for index, name in enumerate(column):
            positions[name] = (40 + depth * 245, 40 + index * 82)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        'role="img" aria-label="Function call graph" width="100%">',
        """<defs><marker id="call-arrow" markerWidth="8" markerHeight="8"
        refX="6" refY="4" orient="auto"><path d="M0,0 L0,8 L7,4 z"
        fill="#91a2bf"/></marker></defs>""",
        f'<rect width="{width}" height="{height}" rx="12" fill="#fbfcff"/>',
    ]
    for caller, callee in sorted(edges):
        x1, y1 = positions[caller]
        x2, y2 = positions[callee]
        parts.append(
            f'<path d="M{x1 + 185} {y1 + 25} H{x2 - 12} V{y2 + 25} H{x2}" '
            'fill="none" stroke="#91a2bf" stroke-width="1.7" '
            'marker-end="url(#call-arrow)"/>'
        )
    for name in names:
        x, y = positions[name]
        label = escape(name if len(name) <= 25 else f"{name[:22]}...")
        parts.append(
            f'<rect x="{x}" y="{y}" width="185" height="50" rx="10" '
            'fill="#fff" stroke="#dce5f2" stroke-width="1.5"/>'
            f'<text x="{x + 92}" y="{y + 30}" text-anchor="middle" '
            'fill="#243858" font-family="Segoe UI, sans-serif" '
            f'font-size="12" font-weight="600">{label}()</text>'
        )
    parts.append("</svg>")
    return "".join(parts)
