"""Build the two texts embedded for each job ad."""

# (label, JobAd field) in the order they appear in the structured text.
STRUCTURED_FIELDS = (
    ("Role", "role_normalized"),
    ("Seniority", "seniority"),
    ("Domain", "domain"),
    ("Required skills", "skills_required"),
    ("Preferred skills", "skills_preferred"),
    ("Tools", "tools"),
    ("AI skills", "ai_skills"),
)


def _as_text(value) -> str:
    """Join lists with commas; empty values become ''."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v).strip() for v in value if str(v).strip())
    return str(value).strip()


def build_structured_text(ad: dict) -> str:
    """Label: value lines from the structured fields; empty fields are skipped."""
    lines = []
    for label, field in STRUCTURED_FIELDS:
        value = _as_text(ad.get(field))
        if value:
            lines.append(f"{label}: {value}")
    return "\n".join(lines)


def build_full_text(ad: dict) -> str:
    """The ad text as is (no cleaning)."""
    return _as_text(ad.get("text"))
