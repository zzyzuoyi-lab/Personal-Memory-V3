"""Evidence binding for reusable personal methods."""
from context_rules import digest

METHOD_TYPES = {"method", "experience", "project", "knowledge", "meta"}
BOUND_FIELDS = ("type", "origin_type", "title", "summary", "content", "applicability",
                "use_when", "domains", "valid_from", "valid_until", "uncertainty", "context")


def requires_approval(record):
    if record["type"] not in METHOD_TYPES:
        return False
    context = record.get("context")
    return not (record["origin_type"] in {"objective", "third_party"}
                and (not context or context["claim_kind"] == "external_knowledge"))


def method_digest(record):
    return digest({field: record.get(field) for field in BOUND_FIELDS})


def check_evidence(record, evidence):
    if not evidence or evidence["digest"] != method_digest(record):
        raise ValueError("reusable personal method requires approval bound to this text and scope")
    if not evidence["locator"].startswith(("conversation://", "https://")) or not evidence["quote"].strip():
        raise ValueError("method approval requires a locatable owner quote")


def check_submission(record):
    if requires_approval(record) or record.get("method_approval"):
        check_evidence(record, record.get("method_approval"))


def check_admission(candidate, result, owner_confirmation):
    if requires_approval(candidate) or requires_approval(result) or candidate.get("method_approval"):
        evidence = candidate.get("method_approval")
        check_evidence(result, evidence)
        expected = {key: evidence[key] for key in ("date", "locator", "quote")}
        if owner_confirmation != expected:
            raise ValueError("reviewer must independently verify the bound owner approval")
        return evidence
    return None


def recall_allowed(record):
    if not requires_approval(record):
        return True
    try:
        evidence = record.get("method_approval")
        check_evidence(record, evidence)
        return record.get("owner_confirmation") == {key: evidence[key] for key in ("date", "locator", "quote")}
    except ValueError:
        return False
