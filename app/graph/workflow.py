from langgraph.graph import END, StateGraph

from app.graph.checkpointer import create_checkpointer
from app.graph.edges import (
    route_after_human_approval,
    route_after_human_revision,
    route_after_input,
    route_after_output_guardrail,
    route_after_review,
)
from app.graph.nodes import (
    human_approval,
    human_revision_docs,
    input_guardrail,
    output_guardrail,
    read_and_analyze,
    review_docs,
    rewrite_docs,
    save_docs,
    write_docs,
)
from app.graph.state import DocumentationState


def build_workflow():
    graph = StateGraph(DocumentationState)
    graph.add_node("input_guardrail", input_guardrail)
    graph.add_node("read_and_analyze", read_and_analyze)
    graph.add_node("write_docs", write_docs)
    graph.add_node("output_guardrail", output_guardrail)
    graph.add_node("review_docs", review_docs)
    graph.add_node("rewrite_docs", rewrite_docs)
    graph.add_node("human_approval", human_approval)
    graph.add_node("human_revision_docs", human_revision_docs)
    graph.add_node("save_docs", save_docs)
    graph.add_node("end", lambda state: state)

    graph.set_entry_point("input_guardrail")
    graph.add_conditional_edges("input_guardrail", route_after_input, {
        "read_and_analyze": "read_and_analyze",
        "end": "end",
    })
    graph.add_edge("read_and_analyze", "write_docs")
    graph.add_edge("write_docs", "output_guardrail")
    graph.add_conditional_edges("output_guardrail", route_after_output_guardrail, {
        "review_docs": "review_docs",
        "rewrite_docs": "rewrite_docs",
        "end": "end",
    })
    graph.add_conditional_edges("review_docs", route_after_review, {
        "rewrite_docs": "rewrite_docs",
        "human_approval": "human_approval",
    })
    graph.add_edge("rewrite_docs", "output_guardrail")
    graph.add_conditional_edges("human_approval", route_after_human_approval, {
        "save_docs": "save_docs",
        "human_revision_docs": "human_revision_docs",
        "end": "end",
    })
    graph.add_conditional_edges("human_revision_docs", route_after_human_revision, {
        "human_approval": "human_approval",
        "output_guardrail": "output_guardrail",
    })
    graph.add_edge("save_docs", END)
    graph.add_edge("end", END)
    return graph.compile(checkpointer=create_checkpointer())


def print_execution_graph(compiled_workflow) -> str:
    diagram = compiled_workflow.get_graph().draw_ascii()
    print("\nLangGraph execution diagram:\n", flush=True)
    print(diagram, flush=True)
    return diagram
