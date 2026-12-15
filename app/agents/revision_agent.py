from app.agents.documentation_agent import generate_documentation


def revise_documentation(source: str, analysis: dict, feedback: str,
                        provider: str = "groq", model_name: str | None = None):
    return generate_documentation(
        source, analysis, provider, model_name, feedback, strict=True
    )
