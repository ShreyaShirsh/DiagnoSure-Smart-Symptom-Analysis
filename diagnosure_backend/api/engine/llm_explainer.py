"""Optional LLM "generation" layer for DiagnoSure (the G in RAG).

The retrieval engine (rag_engine.py) already returns a full, safe answer from
the curated knowledge base, so the app works with zero external dependencies.

This module OPTIONALLY uses LangChain + an LLM to rewrite the retrieved facts
into a warmer, more personalised explanation grounded ONLY in the retrieved
context (classic Retrieval-Augmented Generation). It is fully gated:

  * Disabled unless DIAGNOSURE_USE_LLM=1
  * Needs LangChain + a provider key (OPENAI_API_KEY or ANTHROPIC_API_KEY)
  * Model can be overridden with DIAGNOSURE_LLM_MODEL
  * Any failure falls back silently to the knowledge-base description
  * The reply is checked: if it forgets to advise a doctor, the advice is added

Keeping the LLM grounded in retrieved context (not free-generating medical
claims) is the safety point of RAG and a good thing to explain in a viva.
"""
import logging
import os

logger = logging.getLogger(__name__)

DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
# Current Claude model. Newer Claude models reject a custom temperature, so
# none is set for Anthropic; the prompt keeps the answer short and factual.
DEFAULT_ANTHROPIC_MODEL = "claude-haiku-5-5"
DOCTOR_ADVICE = "Please consult a qualified doctor to confirm this."


def _llm_enabled():
    return os.environ.get("DIAGNOSURE_USE_LLM") == "1"


def _build_llm():
    """Return a LangChain chat model, or None if unavailable."""
    override = os.environ.get("DIAGNOSURE_LLM_MODEL")
    try:
        if os.environ.get("OPENAI_API_KEY"):
            from langchain_openai import ChatOpenAI
            return ChatOpenAI(model=override or DEFAULT_OPENAI_MODEL, temperature=0.2)
        if os.environ.get("ANTHROPIC_API_KEY"):
            from langchain_anthropic import ChatAnthropic
            return ChatAnthropic(model=override or DEFAULT_ANTHROPIC_MODEL, max_tokens=300)
    except Exception:
        logger.warning("Could not build the LLM client; using knowledge-base text.", exc_info=True)
        return None
    return None


_PROMPT = (
    "You are a careful medical information assistant. Using ONLY the context "
    "below, write 2-3 short sentences explaining the most likely condition to "
    "a patient in plain, reassuring language. Do NOT invent symptoms, drugs or "
    "diagnoses beyond the context. Always end by advising them to consult a "
    "qualified doctor for confirmation.\n\n"
    "Patient described: {symptoms}\n"
    "Most likely condition: {disease}\n"
    "Reference description: {description}\n"
    "Reference precautions: {precautions}\n\n"
    "Explanation:"
)


def generate_explanation(symptoms, disease, description, precautions):
    """Return an LLM-written explanation grounded in the retrieved context,
    or None to signal the caller to use the knowledge-base description."""
    if not _llm_enabled():
        return None
    llm = _build_llm()
    if llm is None:
        return None
    try:
        from langchain_core.prompts import ChatPromptTemplate
        from langchain_core.output_parsers import StrOutputParser

        chain = (
            ChatPromptTemplate.from_template(_PROMPT)
            | llm
            | StrOutputParser()
        )
        text = chain.invoke({
            "symptoms": symptoms,
            "disease": disease,
            "description": description,
            "precautions": ", ".join(precautions),
        })
    except Exception:
        # Fall back to the knowledge base, but log why so a retired model or a
        # bad key is visible in the server output instead of failing silently.
        logger.warning("LLM explanation failed; using knowledge-base text.", exc_info=True)
        return None
    text = (text or "").strip()
    if not text:
        return None
    if "doctor" not in text.lower():
        text = f"{text} {DOCTOR_ADVICE}"
    return text
