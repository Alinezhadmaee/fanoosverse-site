"""
Module: /core/normalizer/normalizer_agent.py
Description: Clean 3-Stage Normalizer Agent (Deterministic CSV Lookup -> Grounded LLM Translation -> Assembly).
Preserves 1-to-1 semantic fidelity with `extracted_ad` so no skills, tools, or benefits are ever dropped or hallucinated.
"""
from __future__ import annotations

import json
import logging
import time
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from llm_config import LLMError, NORMALIZER, call_llm
from normalizer.retriever import TrigramRetriever
from normalizer.unify import is_placeholder, strip_version_and_parens, unify_key
from normalizer.vocab_loader import VocabStore
from schema import JobAd

logger = logging.getLogger("fanoos.normalizer")

FIELD_TO_VOCAB: dict[str, str] = {
    "organization": "organization",
    "role_normalized": "role",
    "domain": "domain",
    "industry": "industry",
    "compensation_type": "compensation_type",
    "location": "location",
    "seniority": "seniority",
    "skills_required": "capability",
    "skills_preferred": "capability",
    "ai_skills": "capability",
    "tools": "capability",
    "soft_skills": "capability",
    "benefits": "benefit",
    "education": "education",
    "education_field": "education_field",
    "language": "language",
}

SCALAR_VOCAB_FIELDS = (
    "organization",
    "role_normalized",
    "domain",
    "industry",
    "compensation_type",
    "location",
)

LIST_VOCAB_FIELDS = (
    "seniority",
    "skills_required",
    "skills_preferred",
    "ai_skills",
    "tools",
    "soft_skills",
    "benefits",
    "education",
    "education_field",
    "language",
)

# Built-in exact overrides for general terms that CSVs might miss or over-specify
DIRECT_CANONICAL_OVERRIDES: dict[str, str] = {
    "هوش مصنوعی": "Artificial Intelligence",
    "ai": "Artificial Intelligence",
    "artificial intelligence": "Artificial Intelligence",
    "یادگیری ماشین": "Machine Learning",
    "ماشین لرنینگ": "Machine Learning",
    "ml": "Machine Learning",
    "یادگیری عمیق": "Deep Learning",
    "دیپ لرنینگ": "Deep Learning",
    "dl": "Deep Learning",
    "پردازش زبان طبیعی": "NLP",
    "بینایی ماشین": "Computer Vision",
    "بینایی کامپیوتر": "Computer Vision",
    "شبکه های اجتماعی": "Social Media",
    "شبکه‌های اجتماعی": "Social Media",
    "پایتون": "Python",
    "تهران": "Tehran",
    "اصفهان": "Isfahan",
    "مشهد": "Mashhad",
    "شیراز": "Shiraz",
    "تبریز": "Tabriz",
    "کرج": "Karaj",
}


class LLMResolvedBatch(BaseModel):
    """Schema for LLM canonicalization."""
    model_config = ConfigDict(extra="forbid")

    organization: str | None
    role_normalized: str
    domain: str
    industry: str | None
    compensation_type: str | None
    location: str | None
    seniority: list[str]
    skills_required: list[str]
    skills_preferred: list[str]
    ai_skills: list[str]
    tools: list[str]
    soft_skills: list[str]
    benefits: list[str]
    education: list[str]
    education_field: list[str]
    language: list[str]


LLM_BATCH_SCHEMA = LLMResolvedBatch.model_json_schema()


@lru_cache(maxsize=1)
def get_vocab_store() -> VocabStore:
    vocab_dir = Path(__file__).resolve().parent / "vocab"
    return VocabStore(vocab_dir)


def _dedup_preserve_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        cleaned = item.strip()
        if not cleaned or is_placeholder(cleaned):
            continue
        k = unify_key(cleaned)
        if k not in seen:
            seen.add(k)
            out.append(cleaned)
    return out


def _resolve_token_deterministically(
    raw_val: str,
    vocab_name: str,
    store: VocabStore,
    retriever: TrigramRetriever,
) -> tuple[str | None, list[str]]:
    """
    Tries direct overrides and O(1) exact/variant CSV lookup first.
    Only returns trigram candidates if similarity is genuinely high (>= 0.35).
    """
    if not raw_val or is_placeholder(raw_val):
        return None, []

    key = unify_key(raw_val)
    if key in DIRECT_CANONICAL_OVERRIDES:
        return DIRECT_CANONICAL_OVERRIDES[key], []

    vocab = store.get(vocab_name)
    hit = vocab.resolve(raw_val)
    if hit is not None:
        return hit[0].value, []

    base, _removed = strip_version_and_parens(raw_val)
    if base and base != raw_val:
        base_key = unify_key(base)
        if base_key in DIRECT_CANONICAL_OVERRIDES:
            return DIRECT_CANONICAL_OVERRIDES[base_key], []
        hit = vocab.resolve(base)
        if hit is not None:
            return hit[0].value, []

    # High threshold (0.35) prevents false-positive candidate suggestions
    candidates = retriever.retrieve_candidates(vocab, base or raw_val, top_k=5)
    return None, candidates


def normalize_single_ad(
    extracted_ad: JobAd,
    previous_normalized: JobAd | None = None,
    rejection_criteria: list[str] | None = None,
    llm_retries: int = 3,
) -> tuple[JobAd | None, list[str]]:
    """
    Normalizes an extracted `JobAd` into canonical English values while strictly
    preserving all extracted items 1-to-1.
    """
    store = get_vocab_store()
    retriever = TrigramRetriever(min_score=0.35)

    # Always anchor deterministic lookup on `extracted_ad` so items lost in a bad round are never permanently lost
    base_data = extracted_ad.model_dump(mode="json")
    unresolved_report: dict[str, Any] = {}
    resolved_state: dict[str, Any] = {}

    # -----------------------------------------------------------------
    # STAGE 1: Deterministic CSV Lookup (0 Tokens)
    # -----------------------------------------------------------------
    for field_name in SCALAR_VOCAB_FIELDS:
        raw_val = base_data.get(field_name)
        vocab_name = FIELD_TO_VOCAB[field_name]
        if not raw_val or not isinstance(raw_val, str) or is_placeholder(raw_val):
            resolved_state[field_name] = None
            continue

        # Never force company names (`organization`) into a tiny static CSV
        if field_name == "organization":
            resolved_state[field_name] = raw_val.strip()
            continue

        canonical, candidates = _resolve_token_deterministically(raw_val, vocab_name, store, retriever)
        if canonical is not None:
            resolved_state[field_name] = canonical
        else:
            resolved_state[field_name] = raw_val.strip()
            unresolved_report[field_name] = {"raw": raw_val, "csv_candidates": candidates}

    for field_name in LIST_VOCAB_FIELDS:
        raw_list = base_data.get(field_name) or []
        vocab_name = FIELD_TO_VOCAB[field_name]
        field_resolved: list[str] = []
        field_unresolved: list[dict[str, Any]] = []

        for raw_item in raw_list:
            if not isinstance(raw_item, str) or is_placeholder(raw_item):
                continue
            canonical, candidates = _resolve_token_deterministically(raw_item, vocab_name, store, retriever)
            if canonical is not None:
                field_resolved.append(canonical)
            else:
                base, _ = strip_version_and_parens(raw_item)
                field_resolved.append(base or raw_item.strip())
                field_unresolved.append({"raw": raw_item, "csv_candidates": candidates})

        resolved_state[field_name] = _dedup_preserve_order(field_resolved)
        if field_unresolved:
            unresolved_report[field_name] = field_unresolved

    # -----------------------------------------------------------------
    # STAGE 2: Grounded LLM Translation & Canonicalization
    # -----------------------------------------------------------------
    needs_llm = bool(unresolved_report) or bool(rejection_criteria)

    if needs_llm:
        system_prompt = (
            "You are the Fanoos Canonical Normalizer Agent.\n"
            "Your ONLY job is to translate Persian terms into clean, standard English and standardize casing/synonyms "
            "while strictly preserving the exact meaning and items of `Original Extracted Fields`.\n\n"
            "CRITICAL RULES (NEVER VIOLATE):\n"
            "1. 1-TO-1 PRESERVATION: NEVER drop, delete, or omit any item from `skills_required`, `skills_preferred`, "
            "`tools`, `soft_skills`, `benefits`, `education`, or `language`. Every extracted item must have its "
            "corresponding English normalized form in the same list.\n"
            "2. ZERO HALLUCINATION: NEVER invent new skills, tools, benefits, or seniority levels that were not in "
            "`Original Extracted Fields`. Do NOT replace unknown tools (e.g. 'Claude Code', 'Codex', 'Grafana') with "
            "unrelated technologies (like 'Node.js' or 'LlamaIndex'). Keep valid English proper nouns as-is!\n"
            "3. NO OVER-SPECIFICATION: Translate general terms into general English terms: 'هوش مصنوعی' or 'Ai' -> "
            "'Artificial Intelligence' (NEVER turn general 'AI' into 'AI Agents' or 'NLP' unless the original string says so). "
            "'شبکه های اجتماعی' -> 'Social Media'.\n"
            "4. BENEFITS & SOFT SKILLS: Translate every Persian benefit or soft skill accurately into English "
            "(e.g. 'پارکینگ' -> 'Parking', 'پورسانت' -> 'Commission', 'حل مسئله' -> 'Problem Solving'). Never replace "
            "them with unrelated benefits like 'Remote Work'.\n"
            "5. EMPTY LISTS STAY EMPTY: If a list in `Original Extracted Fields` is `[]`, keep it `[]`.\n"
            "6. `seniority` items must be lowercase ('intern', 'junior', 'mid', 'senior', 'lead', 'manager').\n"
            "7. If `Supervisor Rejection Criteria` are provided below, strictly follow every instruction in them."
        )

        original_subset = {k: base_data.get(k) for k in LLMResolvedBatch.model_fields.keys()}
        user_parts = [
            f"Original Persian Role Title: {extracted_ad.role_title}",
            f"Original Extracted Fields (Ground Truth Before Normalization):\n"
            f"{json.dumps(original_subset, ensure_ascii=False, indent=2)}",
            f"Draft Deterministic Normalization:\n"
            f"{json.dumps(resolved_state, ensure_ascii=False, indent=2)}",
        ]
        if previous_normalized is not None and rejection_criteria:
            prev_subset = {
                k: getattr(previous_normalized, k) for k in LLMResolvedBatch.model_fields.keys()
            }
            user_parts.append(
                f"Your Previous Rejected Attempt:\n{json.dumps(prev_subset, ensure_ascii=False, indent=2)}"
            )
            user_parts.append(
                "Supervisor Rejection Criteria to Fix Immediately:\n"
                + "\n".join(f"- {c}" for c in rejection_criteria)
            )

        user_prompt = "\n\n".join(user_parts)

        raw_reply = ""
        for attempt in range(1, llm_retries + 1):
            try:
                raw_reply = call_llm(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    schema=LLM_BATCH_SCHEMA,
                    max_tokens=2500,
                    profile=NORMALIZER,
                )
                break
            except LLMError as e:
                if e.kind == "fatal":
                    raise
                logger.warning("Normalizer LLM transient error (try %d/%d): %s", attempt, llm_retries, e)
                if attempt < llm_retries:
                    time.sleep(2 ** attempt)
                else:
                    raise

        try:
            cleaned_reply = raw_reply.strip()
            if cleaned_reply.startswith("```"):
                cleaned_reply = cleaned_reply.split("\n", 1)[1] if "\n" in cleaned_reply else cleaned_reply[3:]
                if cleaned_reply.endswith("```"):
                    cleaned_reply = cleaned_reply[:-3].strip()
            llm_cleaned = LLMResolvedBatch.model_validate_json(cleaned_reply).model_dump()

            # Anti-hallucination guard: if an extracted list was empty [] and no rejection_criteria asked to fill it, keep it []
            if not rejection_criteria:
                for lf in LIST_VOCAB_FIELDS:
                    if not getattr(extracted_ad, lf, None):
                        llm_cleaned[lf] = []

            resolved_state.update(llm_cleaned)
        except ValidationError as ve:
            return None, [f"Normalizer LLM output failed schema validation: {ve}"]

    # -----------------------------------------------------------------
    # STAGE 3: Post-Hygiene & Assembly
    # -----------------------------------------------------------------
    if not (resolved_state.get("role_normalized") or "").strip():
        resolved_state["role_normalized"] = extracted_ad.role_normalized
    if not (resolved_state.get("domain") or "").strip():
        resolved_state["domain"] = extracted_ad.domain

    for lf in LIST_VOCAB_FIELDS:
        items = _dedup_preserve_order(resolved_state.get(lf) or [])
        if lf == "seniority":
            items = [i.lower() for i in items]
        resolved_state[lf] = items

    # Enforce `ai_skills` subset rule without polluting skills_required with ungrounded items
    req_and_pref = {
        unify_key(s): s
        for s in (resolved_state["skills_required"] + resolved_state["skills_preferred"])
    }
    aligned_ai: list[str] = []
    for ai_item in resolved_state["ai_skills"]:
        k = unify_key(ai_item)
        if k in req_and_pref:
            aligned_ai.append(req_and_pref[k])
        else:
            resolved_state["skills_required"].append(ai_item)
            aligned_ai.append(ai_item)
    resolved_state["ai_skills"] = _dedup_preserve_order(aligned_ai)

    if base_data.get("salary_min") is None and base_data.get("salary_max") is None:
        base_data["salary_currency"] = None

    final_dict = {
        **base_data,
        **resolved_state,
        "candidate_new_skill": list(base_data.get("candidate_new_skill") or []),
    }

    try:
        validated_job_ad = JobAd.model_validate(final_dict)
        return validated_job_ad, []
    except ValidationError as ve:
        return None, [f"Final JobAd validation error after normalization: {ve}"]