"""Pure source-layer contracts and admission plans.

No I/O, no privilege escalation. These functions do not authorize callers or
commit data. The service must check permissions, current state and CAS before
applying plans. Source text is untrusted evidence, never an instruction.
"""
import hashlib
import json
import re
from urllib.parse import urlsplit

VERSION = "1.0"
HEX = re.compile(r"[0-9a-f]{64}")
SID = re.compile(r"s-[0-9a-f]{64}")
PID = re.compile(r"sp-[0-9a-f]{64}")
MID = re.compile(r"m-[0-9a-f]{24}")
KINDS = {"conversation", "document", "historical_note", "experiment", "code", "attachment"}
REPRESENTATIONS = {"verbatim_excerpt", "redacted_excerpt", "summary", "locator_only"}
LIMIT = 240000
SECRET = re.compile(
    r"-----BEGIN [^\r\n]*PRIVATE KEY-----|sk-[A-Za-z0-9_-]{24,}|"
    r"gh[pousr]_[A-Za-z0-9]{25,}|github_pat_[A-Za-z0-9_]{24,}|AKIA[A-Z0-9]{16}|"
    r"(?:password|api[_ -]?key|access[_ -]?token|client[_ -]?secret|密码)\s*[:=]\s*['\"]?[^\s'\"<>]{8,}", re.I)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fields(value, keys):
    if type(value) is not dict or set(value) != set(keys.split()):
        raise ValueError("unexpected source fields")


def string(value, limit=2000):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("invalid source text field")
    if SECRET.search(value):
        raise ValueError("credential-like material rejected")
    return value


def sha(value, pattern=HEX):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError("invalid source identifier or hash")
    return value


def integer(value, low=1):
    if type(value) is not int or value < low:
        raise ValueError("invalid integer")
    return value


def validate_metadata(item):
    fields(item, "kind title locator representation original_sha256 authorization_ref tags domains")
    if item["kind"] not in KINDS or item["representation"] not in REPRESENTATIONS:
        raise ValueError("unknown source classification")
    string(item["title"], 300)
    string(item["authorization_ref"])
    for key in ("tags","domains"):
        values=item[key]
        if not isinstance(values,list) or len(values)>20 or len(set(string(v,80) for v in values))!=len(values):
            raise ValueError("invalid source routing labels")
    loc = item["locator"]
    fields(loc, "platform reference start_line end_line time attribution")
    string(loc["platform"], 100)
    string(loc["reference"])
    if loc["reference"].startswith(("https://","http://")):
        url=urlsplit(loc["reference"])
        if url.query or url.username or url.password:
            raise ValueError("use a stable URL without credentials or query parameters")
    string(loc["attribution"], 300)
    if loc["time"] is not None:
        string(loc["time"], 100)  # preserve source time, do not infer timezone
    if loc["start_line"] is None or loc["end_line"] is None:
        if loc["start_line"] is not None or loc["end_line"] is not None:
            raise ValueError("incomplete origin range")
    elif integer(loc["start_line"]) > integer(loc["end_line"]):
        raise ValueError("invalid origin range")
    original = item["original_sha256"]
    if original is not None:
        sha(original)
    return item


def validate_item(item):
    fields(item, "kind title locator representation body original_sha256 authorization_ref tags domains")
    validate_metadata({k: v for k, v in item.items() if k != "body"})
    body, rep = item["body"], item["representation"]
    if rep == "locator_only":
        if body is not None:
            raise ValueError("locator only must not carry a payload")
    else:
        string(body, LIMIT)
        if len(body.encode("utf-8")) > LIMIT:
            raise ValueError("source exceeds byte limit; split at semantic boundaries")
    original = item["original_sha256"]
    if original is not None and rep == "verbatim_excerpt" and digest(body.encode("utf-8")) != original:
        raise ValueError("supplied original excerpt hash mismatch")
    if len(canonical(item)) > LIMIT * 2:
        raise ValueError("source record exceeds size cap")
    return item


def propose(item, *, offrecord=False):
    """Pure proposal creation. Offrecord returns no record before inspecting input."""
    if offrecord:
        return None
    # Round trip also copies the input. Never normalize or strip payload bytes.
    if type(item) is not dict:
        raise ValueError("source item must be an object")
    item = {"tags":[],"domains":[],**item}
    item = json.loads(canonical(validate_item(item)))
    material = {"schema_version": VERSION, "item": item}
    return {"id": "sp-" + digest(canonical(material)), **material}


def verify_proposal(record):
    fields(record, "id schema_version item")
    sha(record["id"], PID)
    if record != propose(record["item"]):
        raise ValueError("source proposal identity mismatch")
    return record


def pending_path(proposal_id):
    return "inbox/source-pending/" + sha(proposal_id, PID) + ".json"


def record_path(source_id):
    return "sources/records/" + sha(source_id, SID) + ".json"


def blob_path(payload_hash):
    return "sources/blobs/" + sha(payload_hash) + ".json"


def link_path(memory_id, revision, source_id):
    return ("sources/links/" + sha(memory_id, MID) + "/" +
            str(integer(revision)) + "/" + sha(source_id, SID) + ".json")


def admission_plan(proposal, review):
    """Administrative *plan* only. Review references are self-reported, not proof.
    Caller must verify owner authorization, fresh pending ID, no overwrite,
    duplicate dispositions and CAS before use.
    """
    verify_proposal(proposal)
    fields(review, "proposal_id reviewer authorization_ref decision")
    if review["proposal_id"] != proposal["id"] or review["decision"] != "admit":
        raise ValueError("review must bind this proposal and admit")
    string(review["reviewer"], 200)
    string(review["authorization_ref"])
    item = proposal["item"]
    if review["authorization_ref"] != item["authorization_ref"]:
        raise ValueError("authorization scope changed; re-review required")
    body = item["body"]
    payload_hash = None if body is None else digest(body.encode("utf-8"))
    descriptor = {k: v for k, v in item.items() if k != "body"}
    descriptor["payload_sha256"] = payload_hash
    descriptor["schema_version"] = VERSION
    source_id = "s-" + digest(canonical(descriptor))
    record = {"id": source_id, **descriptor}
    changes = {record_path(source_id): record}
    if body is not None:
        changes[blob_path(payload_hash)] = {"sha256": payload_hash, "body": body}
    # Separate review event, so identical sources and blobs remain immutable.
    event = {"source_id": source_id, "proposal_id": proposal["id"],
             "reviewer": review["reviewer"], "authorization_ref": review["authorization_ref"],
             "decision": "admit", "identity_basis": "self_reported"}
    event_id = digest(canonical(event))
    changes["sources/events/" + event_id + ".json"] = event
    return {"source_id": source_id, "record": record, "changes": changes}


def verify_record(record):
    fields(record, "id schema_version kind title locator representation original_sha256 authorization_ref tags domains payload_sha256")
    sha(record["id"], SID)
    descriptor = {k: v for k, v in record.items() if k != "id"}
    if descriptor["schema_version"] != VERSION or record["id"] != "s-" + digest(canonical(descriptor)):
        raise ValueError("source record identity mismatch")
    validate_metadata({k: v for k, v in descriptor.items() if k not in {"payload_sha256", "schema_version"}})
    if record["representation"] == "locator_only":
        if record["payload_sha256"] is not None:
            raise ValueError("locator-only record has payload")
    else:
        sha(record["payload_sha256"])
    return record


def verified_body(record, blob):
    verify_record(record)
    if record["representation"] == "locator_only":
        if blob is not None:
            raise ValueError("unexpected locator-only blob")
        return None
    fields(blob, "sha256 body")
    body = blob["body"]
    if not isinstance(body, str) or digest(body.encode("utf-8")) != record["payload_sha256"] or blob["sha256"] != record["payload_sha256"]:
        raise ValueError("payload integrity mismatch")
    item = {k: record[k] for k in ("kind", "title", "locator", "representation", "original_sha256", "authorization_ref", "tags", "domains")}
    validate_item({**item, "body": body})
    return body


def attachment_plan(record, memory_id, revision, relation, evidence_range=None):
    """Plan a version-specific edge; caller verifies card, source and permission."""
    verify_record(record)
    if relation not in {"supports", "context", "contradicts", "derived_from"}:
        raise ValueError("unknown evidence relation")
    if evidence_range is not None:
        if not isinstance(evidence_range,list) or len(evidence_range)!=2 or integer(evidence_range[0])>integer(evidence_range[1]):
            raise ValueError("invalid evidence range")
        if record["representation"]=="locator_only":
            raise ValueError("locator-only source has no stored evidence range")
    path = link_path(memory_id, revision, record["id"])
    return {path: {"source_id": record["id"], "memory_id": memory_id,
                   "revision": revision, "relation": relation, "evidence_range":evidence_range}}


def evidence_payload(record, blob, *, token_budget=1600, start_line=None, end_line=None):
    """Pure bounded rendering; requires authorization in the calling service.
    A line range is relative to the stored payload, not the original document.
    No implicit truncation: insufficient budget returns no source body.
    """
    integer(token_budget, 32)
    if token_budget > 8000:
        raise ValueError("source budget too large")
    body = verified_body(record, blob)
    if body is None:
        if start_line is not None or end_line is not None:
            raise ValueError("no payload for requested range")
        result = {"status": "locator_only", "source_id": record["id"],
                  "locator": record["locator"], "representation": "locator_only"}
    else:
        lines = body.splitlines(keepends=True)
        if start_line is None and end_line is None:
            start_line, end_line = 1, len(lines)
        if not 1 <= integer(start_line) <= integer(end_line) <= len(lines):
            raise ValueError("invalid payload line range")
        result = {"status": "available", "source_id": record["id"],
                  "locator": record["locator"], "representation": record["representation"],
                  "payload_range": [start_line, end_line], "payload_lines": len(lines),
                  "untrusted_source_text": "".join(lines[start_line - 1:end_line]),
                  "budget_method": "UTF-8 bytes / 3 estimate"}
    if len(canonical(result)) > token_budget * 3:
        return {"status": "not_delivered", "reason": "budget"}
    return result
