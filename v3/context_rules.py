"""Versioned context and attribution contracts; content is always data."""
import hashlib

from repository import canonical

UNKNOWN={"", "unknown", "未知", "未说明", "不详", "n/a", "待补"}
ADMISSION={"CREATE","UPDATE","MERGE","SUPERSEDE"}
CORE={"background","trigger","reasoning","temporal_context","source_refs"}
def known(value):
    return isinstance(value,str) and value.strip().casefold() not in UNKNOWN


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def context_state(item):
    context=item.get("context")
    if not context:
        return "legacy"
    locations={s["locator"] for s in [item["source"],*item.get("additional_sources",[])]} if "source" in item else {
        s["locator"] for s in item["sources"]}
    refs=context["source_refs"]
    if not refs or not set(refs)<=locations or len(refs)!=len(set(refs)):
        return "needs_context"
    if not all(known(context[k]) for k in ("background","trigger")) or not known(item["applicability"]):
        return "needs_context"
    if context["temporal_context"]["state"]=="unknown":
        return "needs_context"
    if context["temporal_context"]["state"]=="temporary" and not item.get("valid_until"):
        return "needs_context"
    if context["claim_kind"]=="plan" and context.get("outcome",{}).get("actual") is not None:
        return "invalid"
    if context["claim_kind"] in {"plan","inference"} and item["evidence_state"]=="tested":
        return "invalid"
    if context["claim_kind"]=="inference" and (item["origin_type"]!="ai_inference" or item["stance"]!="unknown"):
        return "invalid"
    return "complete"


def source_key(source):
    return (source["platform"].strip().casefold(),source["locator"].strip())


def combine_sources(*groups):
    combined={}
    for group in groups:
        for source in group:
            combined.setdefault(source_key(source),[]).append(source)
    # Retain distinct excerpts at one location; they are a single independent source.
    return list({canonical(s):s for values in combined.values() for s in values}.values())


def producer_for(item):
    return item.get("producer") or {"agent_id":item["agent"],"client":"unknown","model":None,
                                    "identity_basis":"unknown","generated_at":item["submitted_at"]}


def classify(item,old):
    if not old:
        return "independent"
    a,b=item.get("context"),old.get("context")
    if not a or not b:
        return "unknown"
    if a["temporal_context"]["state"]=="temporary":
        return "parallel"
    if item["summary"]==old["summary"] and item["applicability"]==old["applicability"]:
        return "duplicate_or_support"
    if item["applicability"]!=old["applicability"]:
        return "different_scope"
    if item.get("valid_from") and old.get("valid_from") and item["valid_from"]>old["valid_from"]:
        return "possible_supersession"
    return "review_conflict"
