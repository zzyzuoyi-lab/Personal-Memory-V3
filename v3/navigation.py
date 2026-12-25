"""Locate approved records in one V3 snapshot. No built-in entities or external paths."""
import re
import unicodedata

from repository import Unavailable
from method_approval import recall_allowed


def normalized(text):
    return unicodedata.normalize("NFKC", text).strip().casefold()


def matches(text, name):
    name = normalized(name)
    if not name:
        return False
    if name.isascii():
        return bool(re.search(r"(?<![a-z0-9_-])" + re.escape(name) + r"(?![a-z0-9_-])", text))
    return name in text


def locate(snap, question, entity="", limit=6):
    """Return pointers only. Archive access is explicit via read_memory or recall."""
    from shared_memory import CATALOG, current_path, validate
    from task_compiler import applicable
    from retrieval import is_current

    query = normalized(entity or question)
    result = {"active": [], "historical": [], "ambiguous": [], "limited": False}
    if not query:
        return result
    index = snap.document(CATALOG, "index")
    if not index:
        result["limited"] = True
        return result
    seen = set()
    for row in index["entries"]:
        if row["type"] not in {"project", "knowledge"} or not is_current(row):
            continue
        title = normalized(row["title"])
        if not (matches(query, title) or entity and matches(title, query)):
            continue
        path = current_path(row)
        try:
            raw = snap.read(path)
        except Unavailable:
            raw = None
        if not raw:
            result["limited"] = True
            continue
        card = validate("memory", raw)
        if any(card[k] != row[k] for k in ("id", "revision", "type", "title")):
            result["limited"] = True
            continue
        if not applicable(card) or not recall_allowed(card):
            continue
        if title in seen and title not in result["ambiguous"]:
            result["ambiguous"].append(title)
        seen.add(title)
        if len(result["active"]) < limit:
            result["active"].append({"id": row["id"], "revision": row["revision"],
                                     "name": row["title"], "path": path})
        else:
            result["limited"] = True
    if entity and len(seen) > 1:
        result["ambiguous"].append(query)
    return result
