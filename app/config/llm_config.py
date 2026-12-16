from typing import Optional


def get_llm(provider: str = "groq", model_name: Optional[str] = None):
    """Create a Groq or Ollama chat model through one factory."""
    provider = (provider or "groq").strip().lower()
    if provider == "groq":
        import os
        from langchain_groq import ChatGroq

        api_key = os.getenv("GROQ_API_KEY")
        if not api_key:
            raise RuntimeError("GROQ_API_KEY is not configured.")
        return ChatGroq(
            api_key=api_key,
            model=model_name or os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
            temperature=0.2,
        )
    if provider == "ollama":
        import os
        from langchain_ollama import ChatOllama

        return ChatOllama(
            base_url=os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434"),
            model=model_name or os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b"),
            temperature=0.2,
            format="json",
        )
    raise ValueError("Unsupported LLM provider. Use 'groq' or 'ollama'.")
