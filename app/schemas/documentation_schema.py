from pydantic import BaseModel, Field


class DocumentationResult(BaseModel):
    documented_source: str
    readme_content: str
    call_graph_mermaid: str
    metadata: dict = Field(default_factory=dict)
