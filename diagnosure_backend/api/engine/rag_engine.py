"""
DiagnoSure RAG Engine
=====================

The disease-determination "brain" of DiagnoSure. It turns a free-text symptom
description into a ranked list of likely conditions with a confidence score,
risk level, precautions and diet advice.

Design (why it is "strong logic" and not keyword matching)
----------------------------------------------------------
1. RETRIEVAL (semantic search):
   Every disease in the knowledge base has a canonical symptom description.
   These are embedded into vectors and stored in a FAISS index. At query time
   the user's free text is embedded the same way and FAISS returns the nearest
   diseases by cosine similarity. This means "pain behind my eyes with a rash"
   matches Dengue even though the exact words differ from the KB.

2. RE-RANKING (hybrid score):
   Pure vector similarity can be noisy on short text, so the final score is a
   weighted blend of:
     - semantic similarity  (understands paraphrases / synonyms)
     - symptom overlap      (rewards concrete matched symptoms, explainable)

3. RISK STRATIFICATION:
   The disease's base risk is escalated using the reported severity, symptom
   duration and any matched red-flag symptoms (e.g. "bleeding gums"), so the
   output is clinically meaningful, not just a label.

Embedding backend
-----------------
The engine tries to use a real sentence-transformer model (MiniLM) for true
semantic embeddings. If that library is not installed, it transparently falls
back to a TF-IDF vectoriser. Either way, FAISS is the vector index, so the
architecture (semantic retrieval + FAISS) is identical.
"""

import os
import json
import re
import threading

import numpy as np
import faiss

_KB_PATH = os.path.join(os.path.dirname(__file__), "knowledge_base.json")

# Blend weights for the hybrid re-ranker (must sum to 1.0)
_W_SEMANTIC = 0.65
_W_OVERLAP = 0.35


# ----------------------------------------------------------------------------
# Embedding backends
# ----------------------------------------------------------------------------
class _SentenceTransformerBackend:
    """Real semantic embeddings via sentence-transformers (MiniLM)."""

    name = "sentence-transformers/all-MiniLM-L6-v2"

    def __init__(self):
        from sentence_transformers import SentenceTransformer
        self.model = SentenceTransformer("all-MiniLM-L6-v2")

    def fit(self, corpus):
        # Nothing to fit; the model is pretrained.
        pass

    def encode(self, texts):
        vecs = self.model.encode(list(texts), convert_to_numpy=True)
        return np.asarray(vecs, dtype="float32")


class _TfidfBackend:
    """Lightweight fallback: TF-IDF vectors. No large model download needed."""

    name = "tfidf-fallback"

    def __init__(self):
        from sklearn.feature_extraction.text import TfidfVectorizer
        # TF-IDF only knows words that appear in the knowledge base, so map
        # everyday wording ("I pee a lot", "thirsty") to the knowledge base's
        # words before vectorising. A sentence-transformer does not need this.
        self.vectorizer = TfidfVectorizer(
            ngram_range=(1, 2), min_df=1, stop_words="english",
            preprocessor=_to_kb_words,
        )
        self._fitted = False

    def fit(self, corpus):
        self.vectorizer.fit(corpus)
        self._fitted = True

    def encode(self, texts):
        if not self._fitted:
            raise RuntimeError("TF-IDF backend must be fit() before encode().")
        mat = self.vectorizer.transform(list(texts)).toarray()
        return np.asarray(mat, dtype="float32")


def _build_backend():
    """Prefer real embeddings; fall back to TF-IDF if unavailable."""
    if os.environ.get("DIAGNOSURE_FORCE_TFIDF") == "1":
        return _TfidfBackend()
    try:
        return _SentenceTransformerBackend()
    except Exception:
        return _TfidfBackend()


# ----------------------------------------------------------------------------
# Text / symptom utilities
# ----------------------------------------------------------------------------
def _normalise(text):
    text = (text or "").lower()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


# Everyday word forms mapped to the word the knowledge base uses, applied to
# both the user's text and the symptom phrases before they are compared
# ("I pee a lot" -> urination, "short of breath" -> shortness of breath).
# Used for symptom matching, and by the TF-IDF search (which only knows the
# knowledge base's own words); a sentence-transformer sees the original text.
_WORD_FORMS = {
    "pee": "urination", "peeing": "urination", "urinate": "urination", "urinating": "urination",
    "lost": "loss", "losing": "loss", "short": "shortness",
    "thirsty": "thirst", "tired": "fatigue", "tiredness": "fatigue", "exhausted": "fatigue",
    "dizzy": "dizziness", "nauseous": "nausea", "vomit": "vomiting", "vomited": "vomiting",
    "sneeze": "sneezing", "sneezes": "sneezing", "coughing": "cough", "coughs": "cough",
    "headaches": "headache", "rashes": "rash", "itching": "itchy", "itch": "itchy",
    "aches": "ache", "aching": "ache", "burns": "burning", "feverish": "fever",
    "bleed": "bleeding", "bleeds": "bleeding", "swollen": "swelling", "sweats": "sweating",
    "blurry": "blurred", "hungry": "hunger", "frequently": "frequent",
    "pregnant": "pregnancy",
}


# Everyday phrases that say how often, rewritten to the knowledge base's
# wording before single words are mapped: "I pee a lot" is "frequent
# urination". Matched on normalised text.
_PHRASE_FORMS = [
    (re.compile(r"\b(?:pee|peeing|urinate|urinating|urination)\s+(?:a lot|so much|too much|all the time|often|frequently)\b"),
     "frequent urination"),
    # "I need to go (to the toilet) all the time"
    (re.compile(r"\b(?:need|needing|have|having|want|wanting)\s+to\s+(?:go|pee|urinate)"
                r"(?:\s+to\s+the\s+(?:toilet|bathroom|washroom|loo))?\s+"
                r"(?:a lot|all the time|often|frequently|so often|again and again)\b"),
     "frequent urination"),
]


def _to_kb_words(text):
    """Normalise text and rewrite everyday phrases and word forms into the
    knowledge base's vocabulary."""
    text = _normalise(text)
    for pattern, replacement in _PHRASE_FORMS:
        text = pattern.sub(replacement, text)
    return " ".join(_WORD_FORMS.get(t, t) for t in text.split())


def _tokenise(text):
    return set(_to_kb_words(text).split())


# Filler / positional words that must not, on their own, count as a symptom or
# red-flag match (they caused "weakness on one side" to match "...on one side").
_PHRASE_STOPWORDS = {
    "a", "an", "the", "of", "on", "in", "at", "to", "and", "or", "with",
    "both", "one", "two", "side", "sides", "life", "for", "my", "your",
    "is", "are", "when", "very", "some", "any", "feeling", "sensation",
}


# Generic descriptor / body-part words. They are fine as PART of a match, but
# one of them on its own must not count: otherwise "pain behind my eyes" was
# reported as matching "joint pain", "muscle pain", "chest pain" and "red eyes".
_GENERIC_TOKENS = {
    "pain", "painful", "ache", "aches", "aching", "discomfort", "pressure",
    "sensitivity", "loss", "high", "low", "mild", "severe", "dry", "itchy",
    "watery", "red", "eyes", "eye", "chest", "head", "skin", "body", "nose",
    "throat",
}


# Qualifier words that may be missing from the user's text without changing
# which symptom it is: "fever" still means "high fever" / "low grade fever",
# "rash" still means "skin rash". A word NOT in this list carries the meaning
# ("cloudy" urine, "joint" pain, weight "gain"), so it has to be present.
_SOFT_QUALIFIERS = {
    "high", "low", "mild", "severe", "persistent", "prolonged", "dull",
    "throbbing", "grade", "constant", "sudden", "chronic", "slight", "sharp",
    "skin", "body", "general", "behind", "around",
}


def _content_tokens(phrase):
    """Meaningful tokens of a phrase: drop stopwords and 1-2 char noise."""
    return {t for t in _tokenise(phrase)
            if t not in _PHRASE_STOPWORDS and len(t) >= 3}


def _phrase_matches(phrase, query_tokens, strict=False):
    """Decide whether a phrase is present in the query tokens.

    strict=False (symptoms): every content token appears, OR at least one
    specific token appears (not a generic word like 'pain' or 'eyes') and
    every missing token is only a soft qualifier. So 'rash' matches
    'skin rash' and 'fever' matches 'high fever', but 'pain' does not match
    'joint pain' and 'urine' does not match 'cloudy urine'. These matches are
    shown to the user as the reason for a result, so precision comes first.
    strict=True (red flags): every content token must appear, so a critical
    warning like 'blood in urine' does not fire on 'urine' alone -- high
    precision, because red flags escalate the risk level."""
    content = _content_tokens(phrase)
    if not content:
        return False
    hit_tokens = content & query_tokens
    if hit_tokens == content:
        return True
    if strict:
        return False
    if not (hit_tokens - _GENERIC_TOKENS):
        return False
    return (content - hit_tokens) <= _SOFT_QUALIFIERS


class DiagnosisEngine:
    """Loads the KB once, builds the FAISS index, and answers queries."""

    def __init__(self, kb_path=_KB_PATH):
        with open(kb_path, "r", encoding="utf-8") as f:
            self.kb = json.load(f)

        self.backend = _build_backend()

        # Corpus = one canonical symptom string per disease.
        corpus = [d["symptom_text"] for d in self.kb]
        self.backend.fit(corpus)

        matrix = self.backend.encode(corpus)
        faiss.normalize_L2(matrix)  # cosine similarity via inner product
        self.index = faiss.IndexFlatIP(matrix.shape[1])
        self.index.add(matrix)

    # -- scoring helpers ----------------------------------------------------
    def _symptom_overlap(self, query_tokens, disease_idx):
        """Fraction of the disease's symptom phrases matched in the query,
        plus the list of matched phrases (used to explain the result)."""
        symptoms = self.kb[disease_idx]["symptoms"]
        if not symptoms:
            return 0.0, []
        matched_phrases = [s for s in symptoms if _phrase_matches(s, query_tokens)]
        return len(matched_phrases) / len(symptoms), matched_phrases

    def _risk_level(self, disease, severity, duration, matched_red_flags):
        """Escalate base risk using severity, duration and red-flag symptoms."""
        order = {"low": 0, "moderate": 1, "high": 2}
        label = {0: "Low", 1: "Moderate", 2: "High"}
        score = order.get(disease.get("base_risk", "low"), 0)

        if severity == "severe":
            score += 1
        elif severity == "moderate":
            score += 0  # neutral

        # Long-lasting symptoms are more concerning.
        if duration in ("1-2weeks", "more-2weeks"):
            score += 1

        # Any matched red flag pushes toward high risk immediately.
        if matched_red_flags:
            score = max(score, 2)

        score = max(0, min(2, score))
        return label[score]

    # -- public API ---------------------------------------------------------
    def diagnose(self, symptoms_text, severity=None, duration=None,
                 medical_history=None, top_k=3):
        """Return a ranked list of candidate diagnoses.

        Parameters
        ----------
        symptoms_text : str   free-text description of symptoms
        severity      : str   'mild' | 'moderate' | 'severe' (optional)
        duration      : str   duration bucket from the form (optional)
        medical_history : str  existing conditions (optional, used for notes)
        top_k         : int   number of candidates to return
        """
        query = _normalise(symptoms_text)
        if not query:
            return []

        query_tokens = _tokenise(symptoms_text)

        # 1) Semantic retrieval over the whole KB.
        q_vec = self.backend.encode([query])
        faiss.normalize_L2(q_vec)
        sims, idxs = self.index.search(q_vec, len(self.kb))
        sims, idxs = sims[0], idxs[0]

        # 2) Hybrid re-rank.
        candidates = []
        plain_tokens = set(query.split())
        for sim, idx in zip(sims, idxs):
            disease = self.kb[idx]
            # Conditions only for a group (pregnancy, children) are skipped
            # unless the description mentions it: otherwise "gestational
            # diabetes" would compete with type 2 diabetes for every user.
            requires = disease.get("requires_any")
            if requires and not (plain_tokens & set(requires)):
                continue
            sim = max(0.0, float(sim))  # clamp tiny negatives
            overlap, matched_phrases = self._symptom_overlap(query_tokens, idx)
            blended = _W_SEMANTIC * sim + _W_OVERLAP * overlap

            matched_red_flags = [
                rf for rf in disease.get("red_flags", [])
                if _phrase_matches(rf, query_tokens, strict=True)
            ]

            candidates.append({
                "idx": int(idx),
                "disease": disease["disease"],
                "semantic": round(sim, 4),
                "overlap": round(overlap, 4),
                "_blended": blended,
                "matched_symptoms": matched_phrases,
                "matched_red_flags": matched_red_flags,
            })

        candidates.sort(key=lambda c: c["_blended"], reverse=True)
        top = candidates[:top_k]
        if not top:
            return []

        # 3) Normalise blended scores into a friendly 0-100 confidence.
        #    Softmax-style relative confidence across the top candidates so the
        #    best match gets a high number and near-ties stay close together.
        blends = np.array([c["_blended"] for c in top], dtype="float64")
        if blends.max() <= 0:
            return []
        exp = np.exp((blends - blends.max()) * 6.0)
        confidence = exp / exp.sum()

        results = []
        for c, conf in zip(top, confidence):
            disease = self.kb[c["idx"]]
            risk = self._risk_level(
                disease, severity, duration, c["matched_red_flags"]
            )
            notes = None
            if medical_history and medical_history.strip():
                notes = (
                    "You reported existing conditions ("
                    + medical_history.strip()
                    + "). Please mention these to your doctor as they may affect "
                    "diagnosis and treatment."
                )

            results.append({
                "disease": disease["disease"],
                "disease_name": disease["disease"],
                "score": round(float(conf) * 100, 1),
                "risk": risk,
                "description": disease["description"],
                "precautions": disease["precautions"],
                "diet": disease["diet"],
                "specialist": disease["specialist"],
                "symptoms": disease["symptoms"],
                "matched_symptoms": c["matched_symptoms"],
                "red_flags_detected": c["matched_red_flags"],
                "semantic_similarity": c["semantic"],
                "symptom_overlap": c["overlap"],
                "notes": notes,
                "engine": self.backend.name,
            })
        return results


# ----------------------------------------------------------------------------
# Lazy singleton so the model / index load only once per process.
# ----------------------------------------------------------------------------
_engine = None
_lock = threading.Lock()


def get_engine():
    global _engine
    if _engine is None:
        with _lock:
            if _engine is None:
                _engine = DiagnosisEngine()
    return _engine
