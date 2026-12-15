from pydantic import BaseModel, Field


class ChecklistItem(BaseModel):
    item: str
    passed: bool
    feedback: str = ""


class ReviewResult(BaseModel):
    passed: bool
    score: int = Field(ge=0, le=100)
    checklist: list[ChecklistItem] = Field(default_factory=list)
    feedback: list[str] = Field(default_factory=list)
