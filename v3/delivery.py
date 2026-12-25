"""Response-only receipts; no query, content, persistent log or credibility effects."""
from uuid import uuid4
import re
from retrieval import estimated

SCENARIOS={"coding","technical-learning","writing","cognitive-discussion","general"}


def delivered(result,entry,options=None,budget=None,scenario="general",sections_requested=False):
    """Attach a receipt for the final projection, never intermediate probes."""
    opts=options or {}
    if opts.keys()-{"receipt","request_id","client","offrecord"} or any(
            key in opts and not isinstance(opts[key],bool) for key in ("receipt","offrecord")):
        raise ValueError("unknown delivery options or invalid flags")
    if not opts.get("receipt") or opts.get("offrecord"):
        return result
    request_id=opts.get("request_id") or uuid4().hex
    client=opts.get("client") or "unknown"
    if not isinstance(request_id,str) or not isinstance(client,str) or not re.fullmatch(
            r"[A-Za-z0-9_.-]{1,80}",request_id) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,48}",client):
        raise ValueError("request_id/client must be short labels")
    if scenario not in SCENARIOS:
        raise ValueError("unknown task scenario")
    rows=result.get("items",[]) if entry=="recall" else result.get("memories",[]) if entry=="task_context" else (
        [result["memory"]] if result.get("memory") else [])
    delivered_ids=[]
    for r in rows:
        if not r or "id" not in r:
            continue
        key=(r["id"],r["revision"])
        if any((v["id"],v["revision"])==key for v in delivered_ids):
            continue
        sections=sorted(r.get("content",{}))+(["_context"] if "context" in r else [])
        level=("index_delivery" if entry=="recall" else "section_delivery" if sections_requested and sections
               else "body_delivery" if sections else "summary_delivery")
        delivered_ids.append({"id":key[0],"revision":key[1],"level":level,
                              **({"sections":sections} if entry!="recall" else {})})
    return {**result,"delivery_receipt":{"request_id":request_id,"entry":entry,"client":client,
        "identity_basis":"unknown" if client=="unknown" else "self_reported","scenario":scenario,
        "commit":result.get("commit"),"freshness":result.get("freshness"),"delivered":delivered_ids,
        "estimated_payload_tokens":estimated(result),"budget":budget,
        "excluded":{"budget_or_limit":int(bool(result.get("truncated") or result.get("omitted_budget_fields"))),
                    **result.get("excluded",{})},"persistence":"none","claim":"delivered only"}}
