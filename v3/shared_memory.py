"""V3.1 record validation and transactional memory workflows."""
from datetime import datetime
from method_approval import check_admission, check_submission, recall_allowed
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import unicodedata
import uuid

from jsonschema import Draft202012Validator, FormatChecker

from repository import CONFIG, Conflict, Snapshot, Unavailable, canonical, stamp
from context_rules import ADMISSION, classify, combine_sources, context_state, digest, producer_for, source_key

VERSION = CONFIG["schema_version"]
ROOT_INDEX = CONFIG["index_root"]
CATALOG = "index/catalog.json"
TYPES = "identity preference trait cognition experience method project knowledge goal question meta".split()
PERSONAL = {"identity", "preference", "trait", "cognition", "goal"}
DOMAIN_LABELS = {
    "projects": "项目与决策",
    "personal": "个人背景与偏好",
    "general": "通用知识与方法",
}
TYPE_LABELS = dict(zip(TYPES, ["身份背景","长期偏好","个人特质","个人认知","经历教训","工作方法",
                              "项目交付","技术知识","目标方向","开放问题","元知识"]))
SEMANTIC = ("type","origin_type","title","summary","tags","domains","use_when","content","applicability",
            "uncertainty","stance","evidence_state","related","valid_from","valid_until")
ID_PATTERNS = {"m":re.compile(r"m-[a-f0-9]{24}"),"c":re.compile(r"c-[a-f0-9]{24}")}
SECRET = re.compile(r"-----BEGIN [^\r\n]*PRIVATE KEY-----|(?:sk-[A-Za-z0-9_-]{24,}|gh[pousr]_[A-Za-z0-9]{25,}|github_pat_[A-Za-z0-9_]{24,}|AKIA[A-Z0-9]{16})|(?:password|api[_ -]?key|access[_ -]?token|client[_ -]?secret|密码)\s*[:=]\s*['\"]?[^\s'\"<>]{8,}",re.I)
FORMATS = FormatChecker()


@FORMATS.checks("date-time", raises=ValueError)
def rfc3339(value):
    if not isinstance(value,str):
        return True
    return bool(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})",value)) and datetime.fromisoformat(value).tzinfo is not None


SCHEMAS = {p.name.split(".")[0]:Draft202012Validator(json.loads(p.read_text(encoding="utf-8")),
            format_checker=FORMATS) for p in Path(__file__).with_name("schemas").glob("*.schema.json")}


def strings(value):
    if isinstance(value,str):
        yield value
    elif isinstance(value,dict):
        for key,item in value.items():
            yield from strings(key)
            yield from strings(item)
    elif isinstance(value,list):
        for item in value:
            yield from strings(item)


def clean(value):
    if any(SECRET.search(text) for text in strings(value)):
        raise ValueError("credential-like data rejected")
    return value


def validate(kind,value):
    issue = next(SCHEMAS[kind].iter_errors(value),None)
    if issue:
        field = ".".join(map(str,issue.absolute_path)) or "root"
        raise ValueError(f"invalid {kind} schema at {field} ({issue.validator})")
    clean(value)
    if kind=="candidate" and value.get("producer") and value["producer"]["agent_id"].casefold() in {
            "owner","administrator","admin","verified","memory-admin"}:
        raise ValueError("producer identity cannot claim roles or attestation")
    if kind in {"memory","candidate"} and context_state(value)=="invalid":
        raise ValueError("plan or inference conflicts with claim attribution, stance or tested status")
    if kind in {"memory","candidate"}:
        if not all(value[field].strip() for field in ("title","summary")):
            raise ValueError("title and summary cannot be blank")
        sources=value["sources"] if kind=="memory" else [value["source"],*value.get("additional_sources",[])]
        if any(not s[field].strip() for s in sources for field in ("platform","locator","quote")):
            raise ValueError("source platform, locator and quote must be meaningful")
        if value["origin_type"] in {"objective","user_explicit","third_party"} and not any(
            s["origin_type"]==value["origin_type"] for s in sources):
            raise ValueError("claim attribution must have a matching source")
        if kind=="memory" and value["type"]=="trait" and (
            not value["owner_confirmation"] or len({source_key(s) for s in sources})<2):
            raise ValueError("formal trait requires owner confirmation and two independently locatable sources")
        start,end=value.get("valid_from"),value.get("valid_until")
        if start and end and datetime.fromisoformat(start)>=datetime.fromisoformat(end):
            raise ValueError("valid_until must be after valid_from")
    cap = 760000 if kind=="index" and value.get("kind")=="catalog" else {"candidate":65536,"memory":256000,"event":16000,"index":240000}[kind]
    if len(canonical(value)) > cap:
        raise ValueError(f"{kind} exceeds the allowed size")
    return value


def checked_id(value,type_):
    if not ID_PATTERNS[type_].fullmatch(value):
        raise ValueError(f"invalid {type_} identifier")
    return value


def normalize(value):
    if isinstance(value,str):
        return unicodedata.normalize("NFC",value.replace("\r\n","\n").replace("\r","\n")).strip()
    if isinstance(value,list):
        return [normalize(v) for v in value]
    if isinstance(value,dict):
        return {k:normalize(v) for k,v in value.items()}
    return value


def candidate_material(candidate):
    payload = {k:v for k,v in candidate.items() if k not in {"id","agent","submitted_at","confirmation","producer"}}
    return canonical(normalize(payload))


def identity(record):
    return "c-"+hashlib.sha256(candidate_material(record)).hexdigest()[:24]


def candidate(item):
    if set(item) & {"id","schema_version","submitted_at","confirmation"}:
        raise ValueError("reserved fields are assigned by the service")
    result = normalize({**item,"schema_version":"3.2" if "context" in item else VERSION,"submitted_at":stamp(),"confirmation":"pending"})
    result["id"] = identity(result)
    return validate("candidate",result)


def verified_candidate(item,ident):
    validate("candidate",item)
    if item["id"]!=ident or identity(item)!=ident or normalize(item)!=item:
        raise ValueError("candidate ID/content mismatch")
    return item


def current_path(card):
    return f"memory/{card['type']}/{card['id']}.json"


def review_path(ident):
    return f"inbox/review/{ident}.json"


def pending_path(ident):
    return f"inbox/pending/{ident}.json"


def processed_path(ident):
    return f"inbox/processed/{ident}.json"


def history_path(ident,revision):
    return f"history/{ident}/{revision}.json"


def route_text(card):
    return " | ".join([card["title"],card["summary"],*card["use_when"][:1]])[:220]


def catalog_entry(card):
    keys=("id","type","title","summary","tags","use_when","domains","revision","status","priority")
    return {**{k:card[k] for k in keys},"valid_from":card.get("valid_from"),
            "valid_until":card.get("valid_until"),"route":card.get("route",route_text(card))}


def build_index(cards,ref):
    groups = {}
    manifest = []
    for card in sorted(cards,key=lambda c:c["id"]):
        manifest.append(catalog_entry(card))
        if card["status"] != "active":
            continue
        for domain in set(card["domains"] or ["general"]):
            groups.setdefault(domain,{}).setdefault(card["type"],[]).append(card)
    result,domains = {},[]
    for domain,types in sorted(groups.items()):
        domain_path = f"index/domains/{domain}.json"
        domains.append({"id":domain,"path":domain_path,"description":DOMAIN_LABELS.get(domain,domain)})
        topics = []
        for type_,rows in sorted(types.items()):
            rows.sort(key=lambda c:c["id"])
            for pos in range(0,len(rows),12):
                topic_id = f"{domain}-{type_}-{pos//12+1}"
                path = f"index/topics/{topic_id}.json"
                entries = [{**{k:c[k] for k in ("id","revision","type","title","summary","tags","use_when","priority")},
                            "path":current_path(c),"valid_from":c.get("valid_from"),"valid_until":c.get("valid_until")}
                           for c in rows[pos:pos+12]]
                keywords = list(dict.fromkeys(tag for row in entries for tag in row["tags"]))
                previews = [c.get("route",route_text(c)) for c in rows[pos:pos+12]]
                topics.append({"id":topic_id,"label":TYPE_LABELS[type_],"path":path,"count":len(entries),
                               "keywords":keywords[:8],"preview":previews})
                result[path] = validate("index",{"schema_version":VERSION,"kind":"topic","id":topic_id,"entries":entries})
        result[domain_path] = validate("index",{"schema_version":VERSION,"kind":"domain","id":domain,"topics":topics})
    result[CATALOG] = validate("index",{"schema_version":VERSION,"kind":"catalog","entries":manifest})
    result[ROOT_INDEX] = validate("index",{"schema_version":VERSION,"kind":"root","data_ref":ref,"domains":domains})
    return result


def safe_reference(path,prefix):
    from repository import safe_path
    if not safe_path(path).startswith(prefix):
        raise ValueError("invalid index reference")
    return path


class Service:
    def __init__(self,remote,cache,*,use_embeddings=None):
        if remote.ref.startswith("memory-v3-review-"):
            raise ValueError("proposal refs cannot be used as a memory store")
        self.remote,self.cache = remote,cache
        self.embed = use_embeddings

    def fresh(self,offline=False,*,max_age_seconds=0):
        snap = Snapshot(self.remote,self.cache,offline,max_age_seconds=max_age_seconds)
        root = snap.document(ROOT_INDEX,"index")
        if root is None:
            raise Unavailable("data ref lacks a V3.1 root index")
        if root.get("kind")!="root" or root.get("data_ref")!=self.remote.ref:
            raise Unavailable("configured data ref and root index disagree")
        return snap

    def submit(self,item,offrecord=False,require_context=False):
        if offrecord:
            return {"status":"offrecord"}
        record = candidate(item)
        if require_context and record["schema_version"]!="3.2":
            raise ValueError("new submissions require context and producer")
        check_submission(record)
        ident = record["id"]
        path = pending_path(ident)
        staged = self.cache.stage(path,record)
        if candidate_material(record)!=candidate_material(staged):
            raise Conflict("candidate hash collision in outbox")
        return self.deliver(path,staged,producer_for(record))

    def deliver(self,path,record,contributor=None):
        ident = record["id"]
        if path != pending_path(ident):
            raise ValueError("candidate path mismatch")
        verified_candidate(record,ident)
        try:
            for _ in range(4):
                snap = self.fresh()
                done = snap.read(processed_path(ident))
                present = snap.read(path)
                duplicate_pending = bool(done and present)
                if duplicate_pending:
                    verified_candidate(present,ident)
                    if candidate_material(present)!=candidate_material(record):
                        raise Conflict("pending copy does not match the processed candidate")
                if done:
                    validate("event",done)
                    if done["candidate_id"]!=ident:
                        raise ValueError("processed candidate ID mismatch")
                    present = snap.read(f"inbox/original/{ident}.json")
                    if present is None:
                        raise ValueError("processed candidate lacks its immutable original")
                if present:
                    verified_candidate(present,ident)
                    if candidate_material(present)!=candidate_material(record):
                        raise Conflict("candidate hash collision")
                if done or present:
                    producer=contributor or producer_for(record)
                    initial=producer_for(present)
                    if "producer" in record and (producer["agent_id"],producer["client"],producer["model"]) != (
                            initial["agent_id"],initial["client"],initial["model"]):
                        contribution=f"receipts/{ident}/p-{digest([producer['agent_id'],producer['client'],producer['model']])[:24]}.json"
                        if snap.read(contribution) is None:
                            try:
                                commit=self.remote.apply(snap.commit,{contribution:{"candidate_id":ident,
                                    "producer":producer,"basis":"duplicate self-report","at":stamp()}},
                                    f"memory: record contribution {ident}")
                            except Conflict:
                                continue
                            self.cache.sent(path)
                            return {"status":"already_processed" if done else "duplicate",
                                    "id":ident,"contribution":contribution,"commit":commit}
                    self.cache.sent(path)
                    status = "processed_duplicate_pending" if duplicate_pending else "already_processed" if done else "duplicate"
                    return {"status":status,"id":ident,**snap.metadata()}
                try:
                    commit = self.remote.apply(snap.commit,{path:record},f"memory: submit {ident}")
                    self.cache.sent(path)
                    return {"status":"synced","id":ident,"commit":commit}
                except Conflict:
                    continue
        except Unavailable:
            return {"status":"pending_sync","id":ident}
        return {"status":"pending_sync","id":ident,"reason":"concurrent_changes"}

    def sync(self,limit=20):
        limit = min(100,max(1,limit))
        results = []
        for path,value in self.cache.pending(limit):
            if path.startswith("inbox/pending/"):
                try:
                    check_submission(value)
                except ValueError as error:
                    results.append({"status":"needs_review","id":value["id"],"reason":str(error)})
                    continue
                results.append(self.deliver(path,value))
            elif path.startswith("feedback/"):
                results.append(self.deliver_feedback(path,value))
        return {"results":results}

    def list_candidates(self,state="pending",after="",since="",limit=15):
        if state not in {"pending","review","processed"}:
            raise ValueError("invalid queue")
        if since and not rfc3339(since):
            raise ValueError("since requires a date and timezone")
        snap = self.fresh()
        prefix = f"inbox/{state}/"
        records,next_after = [],None
        paths = [p for p in self.remote.paths(snap.commit,prefix) if p>after]
        page_size = min(40,max(1,limit))
        for i,path in enumerate(paths):
            if i%page_size==0:
                page=paths[i:i+page_size]
                checks=[processed_path(Path(p).stem) for p in page] if state=="pending" else []
                snap.stage_reads([*page,*checks])
            value = snap.read(path)
            if value is None:
                continue
            if since and datetime.fromisoformat(value.get("submitted_at",value.get("at"))) < datetime.fromisoformat(since):
                continue
            if state=="pending":
                ident=Path(path).stem
                verified_candidate(value,ident)
                done=snap.read(processed_path(ident))
                value={**value,"queue_status":"processed_duplicate_pending" if done else "pending",
                       "context_state":context_state(value),"producer_info":producer_for(value)}
            records.append(value)
            if len(records)>=page_size:
                next_after = path
                break
        return {"items":records,"next_after":next_after,**snap.metadata()}

    def reconcile_candidate(self,ident,expected_commit):
        """Remove only a replayed pending copy; preserve the authoritative original and event."""
        checked_id(ident,"c")
        snap=self.fresh()
        if snap.commit!=expected_commit:
            raise Conflict("data ref changed; refresh queue")
        path=pending_path(ident)
        replay=snap.read(path)
        done=snap.read(processed_path(ident))
        if replay is None:
            return {"status":"no_change",**snap.metadata()}
        if not done:
            return {"status":"pending",**snap.metadata()}
        original=verified_candidate(snap.read(f"inbox/original/{ident}.json"),ident)
        verified_candidate(replay,ident)
        if validate("event",done)["candidate_id"]!=ident or candidate_material(original)!=candidate_material(replay):
            raise Conflict("replayed candidate differs from the processed original")
        audit=validate("event",{"schema_version":VERSION,"id":"e-"+uuid.uuid4().hex,"action":"CLEANUP",
            "memory_id":done["memory_id"],"candidate_id":ident,"revision":done["revision"],
            "previous_revision":done["previous_revision"],"owner_confirmation":None,"at":stamp(),
            "assessment":{"truth":"same canonical payload as processed original","attribution":"late pending replay",
                "value":"preserve a consumable queue","reason":"remove only the duplicate pending copy","decision":"supported"}})
        commit=self.remote.apply(snap.commit,{path:None,f"events/{audit['id']}.json":audit},
                                f"memory: reconcile {ident}")
        return {"status":"synced","commit":commit,"event_id":audit["id"]}

    def current_cards(self,snap):
        cards = {}
        paths=self.remote.paths(snap.commit,"memory/")
        snap.prefetch(paths)
        for path in paths:
            card = snap.document(path,"memory")
            if current_path(card)!=path or card["id"] in cards:
                raise ValueError("invalid or duplicate current card path")
            cards[card["id"]] = catalog_entry(card)
        return cards

    def read_catalog(self,snap):
        data=snap.read(CATALOG)
        if data is None:
            raise Unavailable("legacy index; admin must explicitly rebuild before admitting changes")
        data=validate("index",data)
        if data["kind"]!="catalog":
            raise ValueError("invalid catalog kind")
        rows={row["id"]:row for row in data["entries"]}
        if len(rows)!=len(data["entries"]):
            raise ValueError("duplicate card in catalog")
        return rows

    def rebuild_catalog(self,expected_commit,simulate=False):
        snap=self.fresh()
        if snap.commit!=expected_commit:
            raise Conflict("data ref changed; refresh before rebuilding")
        indices=build_index(self.current_cards(snap).values(),self.remote.ref)
        changes={p:None for p in self.remote.paths(snap.commit,"index/") if p not in indices}
        snap.stage_reads(indices)
        changes.update({p:v for p,v in indices.items() if snap.read(p)!=v})
        if simulate or not changes:
            return {"status":"planned" if simulate else "no_change","paths":sorted(changes),**snap.metadata()}
        commit=self.remote.apply(snap.commit,changes,"memory: rebuild derived index")
        return {"status":"synced","commit":commit,"paths":sorted(changes)}

    def review(self,action,assessment,expected_commit,*,candidate_id="",memory_id="",expected_revision=0,
               owner_confirmation=None,patch=None,review_context=None,reviewer=None,proposal=None,verify_context=False):
        if action not in {"CREATE","UPDATE","MERGE","SUPERSEDE","REVIEW","DEFER","ARCHIVE","REJECT","RESTORE","UNDO"}:
            raise ValueError("unknown review operation")
        snap = self.fresh()
        if expected_commit != snap.commit:
            raise Conflict("data ref changed; re-read and re-review")
        if candidate_id:
            checked_id(candidate_id,"c")
            snap.stage_reads([pending_path(candidate_id),processed_path(candidate_id),
                              review_path(candidate_id),f"inbox/original/{candidate_id}.json"])
            item = snap.read(pending_path(candidate_id))
            if item is None or snap.read(processed_path(candidate_id)) is not None:
                raise ValueError("candidate already processed or absent")
            verified_candidate(item,candidate_id)
        else:
            item = None
        if action in {"REVIEW","DEFER","REJECT","CREATE","UPDATE","MERGE","SUPERSEDE"} and not item:
            raise ValueError("candidate required")
        if action in {"ARCHIVE","RESTORE","UNDO"} and item:
            raise ValueError("history operation requires a memory ID, not a candidate")
        if action in {"CREATE","REVIEW","DEFER","REJECT"} and (memory_id or expected_revision):
            raise ValueError("operation must not specify a memory target")
        if action not in {"UPDATE","MERGE","SUPERSEDE"} and patch:
            if action != "CREATE":
                raise ValueError("edits are only permitted when admitting a candidate")
        cards = self.read_catalog(snap) if action not in {"REVIEW","DEFER","REJECT"} else {}
        before_indexes=build_index(cards.values(),self.remote.ref) if action not in {"REVIEW","DEFER","REJECT"} else {}
        prior=cards.get(checked_id(memory_id,"m")) if memory_id else None
        old=validate("memory",snap.read(current_path(prior))) if prior else None
        if old and catalog_entry(old)!=prior:
            raise Conflict("catalog pointer does not match the current memory; rebuild required")
        if action in {"UPDATE","MERGE","SUPERSEDE","ARCHIVE","RESTORE","UNDO"}:
            if not old or old["revision"]!=expected_revision:
                raise Conflict("memory revision changed")
        if item and item["target_memory_id"] and item["target_memory_id"]!=memory_id and action in {"UPDATE","MERGE","SUPERSEDE"}:
            raise ValueError("candidate targets another memory")
        if item and action in ADMISSION and verify_context and not item.get("context"):
            if not review_context or review_context.get("finding") in {"needs_context","duplicate",None}:
                raise ValueError("legacy admission requires an explicit sourced review or deferral")
        if action in ADMISSION and "context" in (patch or {}) and (
                not isinstance(patch["context"],dict) or not patch["context"]):
            raise ValueError("context cannot be cleared")
        if item and action in ADMISSION and item.get("context"):
            if context_state(item)!="complete":
                raise ValueError("candidate needs context; defer or submit a replacement with evidence")
            if (not review_context or review_context.get("finding") in {"needs_context",None}
                    or review_context["finding"]=="duplicate" and action!="MERGE"):
                raise ValueError("record a semantic review finding and its evidence before admission")
            relation=classify(item,old)
            merge_confirmed=False
            if action=="MERGE" and old and old.get("context") and review_context["finding"] in {"duplicate","support"}:
                a,b=item["context"],old["context"]
                fields=("background","trigger","reasoning","temporal_context","limitations","outcome","claim_kind")
                changes_scope=(item["applicability"]!=old["applicability"] or
                               any(a.get(k)!=b.get(k) for k in fields) or
                               any(item.get(k)!=old.get(k) for k in ("valid_from","valid_until","uncertainty")) or
                               set(a["source_refs"])!=set(b["source_refs"]))
                if changes_scope and "context" not in (patch or {}):
                    raise ValueError("explicitly reconcile changed context, evidence and limits, or keep records separate")
                if (item["applicability"]!=old["applicability"] and "applicability" not in (patch or {})) or (
                        item["uncertainty"]!=old["uncertainty"] and "uncertainty" not in (patch or {})):
                    raise ValueError("merge must explicitly retain or reconcile changed applicability and uncertainty")
                if changes_scope and not (set(a["source_refs"])|set(b["source_refs"]))<=set((patch or {})["context"].get("source_refs",[])):
                    raise ValueError("merged context must retain all evidence locators")
                merge_confirmed=True
            if (relation=="review_conflict" and not merge_confirmed or review_context["finding"]=="conflict") and not owner_confirmation:
                raise ValueError("conflicting claims require owner confirmation")
            if action=="MERGE" and not merge_confirmed:
                raise ValueError("same scope/time and explicit semantic duplicate or support required for merge")
            if action=="SUPERSEDE" and (old and old.get("context")) and review_context["finding"]!="supersession":
                raise ValueError("supersession requires a temporal finding and reason")
        contextual = (item and item["schema_version"]=="3.2") or (old and old["schema_version"]=="3.2")
        if contextual and action in (ADMISSION | {"ARCHIVE","RESTORE","UNDO"}) and not reviewer:
            raise ValueError("3.2 formal management requires a reviewer self-report (unknown allowed)")
        event_id = "e-"+uuid.uuid4().hex
        at = stamp()
        card = None
        if action not in {"REVIEW","DEFER","REJECT"}:
            if action in {"ARCHIVE","RESTORE","UNDO"}:
                if action=="RESTORE" and (old.get("context") or {}).get("temporal_context",{}).get("state")=="historical":
                    raise Conflict("apply a sourced revision to restore historical context")
                if action=="ARCHIVE" and old["status"]=="archived" or action=="RESTORE" and old["status"]=="active":
                    raise Conflict("memory is already in the requested state")
                before = snap.read(history_path(memory_id,old["revision"]-1)) if action=="UNDO" and old["revision"]>1 else None
                if before:
                    validate("memory",before)
                    if before["id"]!=memory_id or before["revision"]!=old["revision"]-1:
                        raise ValueError("history identity mismatch")
                card = {**(before or old),"updated_at":at,"revision":old["revision"]+1,
                        "status":before["status"] if before else "active" if action=="RESTORE" else "archived"}
            else:
                patch = patch or {}
                if set(patch)-set(SEMANTIC)-{"priority","validity","context"}:
                    raise ValueError("unknown or protected memory fields in patch")
                if action=="CREATE":
                    fields = {k:item.get(k) for k in SEMANTIC}
                else:
                    # Fields omitted in an amendment remain as they were.
                    if not patch:
                        raise ValueError("amendments require an explicit patch")
                    fields = {k:old.get(k) for k in SEMANTIC}
                    if set(patch) & {"type","stance","origin_type"} and action=="MERGE":
                        raise ValueError("conflicting type, stance or authorship requires separate review")
                fields.update({k:v for k,v in patch.items() if k in SEMANTIC})
                low = assessment.get("low_risk") is True
                objective = (fields["origin_type"]==item["origin_type"]=="objective" and
                             fields["type"] in {"knowledge","method"} and
                             fields["evidence_state"] in {"source_verified","tested"})
                explicit_preference = (fields["origin_type"]==item["origin_type"]=="user_explicit" and
                                       fields["type"]==item["type"]=="preference" and action=="CREATE")
                if assessment.get("decision")!="supported":
                    raise ValueError("admission requires a supported decision")
                if not owner_confirmation and (not low or not (objective or explicit_preference)
                                               or (old and old["type"] in PERSONAL)):
                    raise ValueError("owner confirmation with source, date and quote is required")
                ident = memory_id or ("m-"+candidate_id[2:])
                if not old and ident in cards:
                    raise Conflict("memory identity already exists")
                sources = combine_sources(old["sources"] if old else [],[item["source"],*item.get("additional_sources",[])])
                if fields["type"]=="trait" and len({(s["platform"],s["locator"]) for s in sources})<2:
                    raise ValueError("traits require at least two independently locatable sources")
                sources = list({canonical(s):s for s in sources}.values())
                card = {**fields,"schema_version":VERSION,"id":ident,"revision":old["revision"]+1 if old else 1,
                        "status":"active","created_at":old["created_at"] if old else at,
                        "updated_at":at,"sources":sources,"assessment":assessment,
                        "owner_confirmation":owner_confirmation or (old and old["owner_confirmation"]),
                        "priority":patch.get("priority",old["priority"] if old else "normal"),
                        "validity":patch.get("validity",old["validity"] if old else "")}
                context=patch.get("context",item.get("context") or (old or {}).get("context"))
                if action=="MERGE" and old and old.get("context") and "context" not in patch:
                    context=old["context"]
                card["provenance"]={"candidate_id":candidate_id,"event_id":event_id}
                if context:
                    card.update(schema_version="3.2",context=context)
            validate("memory",card)
            if action in ADMISSION:
                evidence = check_admission(item, card, owner_confirmation)
                if evidence:
                    card["method_approval"] = evidence
            if action in {"RESTORE", "UNDO"} and card["status"] == "active" and not recall_allowed(card):
                raise ValueError("reactivating a personal method requires a sourced review")
            if (card.get("context") or {}).get("temporal_context",{}).get("state")=="historical":
                card["status"]="archived"
            if contextual and (card["schema_version"]!="3.2" or context_state(card)!="complete"):
                raise ValueError("formal operation would discard valid context; provide a sourced contextual revision")
        event = validate("event",{"schema_version":VERSION,"id":event_id,"action":action,
            "memory_id":card["id"] if card else (memory_id or None),"candidate_id":candidate_id or None,
            "revision":card["revision"] if card else None,"previous_revision":old["revision"] if old else None,
            "assessment":assessment,"owner_confirmation":owner_confirmation,"at":at,
            **({"review_context":review_context} if review_context else {}),
            **({"reviewer":reviewer} if reviewer else {}),
            **({"proposal":proposal} if proposal else {})})
        changes = {f"events/{event_id}.json":event}
        if action in {"REVIEW","DEFER"}:
            changes[review_path(candidate_id)] = {**event,"submitted_at":item["submitted_at"]}
        elif item:
            changes[processed_path(candidate_id)] = event
            changes[pending_path(candidate_id)] = None
            # Persist the immutable original alongside the terminal decision.
            path = f"inbox/original/{candidate_id}.json"
            previous = snap.read(path)
            if previous is not None:
                raise ValueError("duplicate original candidate path")
            changes[path] = item
            if snap.read(review_path(candidate_id)) is not None:
                changes[review_path(candidate_id)] = None
        if card:
            cards[card["id"]] = card
            if any(edge["target"]==card["id"] or edge["target"] not in cards for edge in card["related"]):
                raise ValueError("semantic relations must reference a different existing memory")
            if old and current_path(old)!=current_path(card):
                changes[current_path(old)] = None
            changes[current_path(card)] = card
            hp = history_path(card["id"],card["revision"])
            if snap.read(hp) is not None:
                raise Conflict("history revision already exists")
            changes[hp] = card
            indices = build_index(cards.values(),self.remote.ref)
            affected=[path for path in before_indexes.keys()|indices.keys()
                      if before_indexes.get(path)!=indices.get(path)]
            snap.stage_reads(affected)
            for path in affected:
                before,after=before_indexes.get(path),indices.get(path)
                if snap.read(path)!=before:
                    raise Conflict("derived index disagrees with catalog; rebuild required")
                changes[path]=after
        commit = self.remote.apply(snap.commit,changes,f"memory: {action.lower()} {event_id}")
        if card:
            from retrieval import prune_vectors,vectors
            try:
                prune_vectors(self.cache,card["id"])
                if self.embed and card["status"]=="active":
                    vectors(self.cache,self.embed,[card])
            except (OSError,ValueError,sqlite3.Error):
                pass
        return {"status":"synced","commit":commit,"event_id":event_id,
                "memory_id":event["memory_id"],"revision":event["revision"]}

    def read_memory(self,ident,path="",revision=0,include_history=False,include_evidence=False,expected_commit="",expected_revision=0,sections=None,token_budget=1800,*,snapshot=None,required_scenario=None,max_age_seconds=0):
        from retrieval import estimated,is_current
        checked_id(ident,"m")
        if not 32<=token_budget<=8000 or sections is not None and (
                not isinstance(sections,list) or not all(isinstance(k,str) for k in sections)):
            raise ValueError("valid sections and token budget required")
        if revision<0 or revision and not include_history:
            raise ValueError("revision requires explicit history mode")
        snap = snapshot or self.fresh(offline=True,max_age_seconds=0 if expected_commit else max_age_seconds)
        if expected_commit and snap.commit!=expected_commit:
            raise Conflict("ref advanced; refresh the index")
        if revision:
            path = history_path(ident,revision)
        elif path:
            if path not in {f"memory/{type_}/{ident}.json" for type_ in TYPES}:
                raise ValueError("memory path does not match ID")
        elif snap.freshness!="stale":
            from retrieval import catalog_index
            catalog=catalog_index(snap)
            if catalog is not None:
                pointer=catalog.by_id.get(ident)
                if not pointer:
                    return {"memory":None,**snap.metadata()}
                path=current_path(pointer)
            else:
                paths = [p for p in self.remote.paths(snap.commit,"memory/") if p.endswith(f"/{ident}.json")]
                if len(paths)>1:
                    raise ValueError("duplicate current memory ID")
                if not paths:
                    return {"memory":None,**snap.metadata()}
                path = paths[0]
        else:
            raise Unavailable("supply the cached index path to read offline")
        card = snap.read(path) if revision else snap.document(path,"memory")
        if card is not None:
            if revision:
                validate("memory",card)
            if not include_history and not recall_allowed(card):
                return {"memory":None,**snap.metadata()}
            if card["id"]!=ident or (revision and card["revision"]!=revision) or (not revision and current_path(card)!=path):
                raise ValueError("memory pointer mismatch")
            if expected_revision and card["revision"]!=expected_revision:
                raise Conflict("selected memory revision changed")
            from task_compiler import applicable,confirmation_allows
            scoped=[tag[9:] for tag in card["tags"] if tag.startswith("scenario:")]
            if required_scenario is not None and scoped and required_scenario not in scoped:
                return {"memory":None,"reason":"scenario",**snap.metadata()}
            if not confirmation_allows(card) or not include_history and not applicable(card):
                card = None
        def take(target,key,value):
            if estimated({**target,key:value})>token_budget:
                return False
            target[key]=value
            return True
        skipped=[]
        if card:
            result={k:card[k] for k in ("id","type","revision","status")}
            result["context_state"]=context_state(card)
            essentials={k:card[k] for k in ("summary","applicability","uncertainty","origin_type","stance","evidence_state")}
            if "context" in card:
                context=card["context"]
                essentials["context_boundary"]={k:context[k] for k in ("claim_kind","temporal_context","limitations") if k in context}
            for key in ("valid_from","valid_until","validity"):
                if card.get(key):
                    essentials[key]=card[key]
            if estimated({**result,**essentials})>token_budget:
                return {"memory":None,"reason":"required_boundaries_exceed_budget","estimated_tokens":estimated(None),
                        "omitted_budget_fields":list(essentials),"budget_method":"UTF-8 bytes / 3 estimate for memory payload",
                        **snap.metadata()}
            result.update(essentials)
            for key in ("title","priority","related","tags","domains","use_when"):
                if not take(result,key,card[key]):
                    skipped.append(key)
            content={}
            for key,value in card["content"].items():
                if sections is not None and key not in sections:
                    continue
                if not take(result,"content",{**content,key:value}):
                    skipped.append("content."+key)
                else:
                    content[key]=value
            if include_evidence or sections is not None and "_context" in sections:
                if "context" in card and not take(result,"context",card["context"]):
                    skipped.append("context")
            if include_evidence:
                for key in ("sources","owner_confirmation","assessment","provenance"):
                    if key not in card:
                        continue
                    if not take(result,key,card[key]):
                        skipped.append(key)
            card=result
        from copy import deepcopy
        return {"memory":deepcopy(card),"estimated_tokens":estimated(card),"omitted_budget_fields":skipped,
                "budget_method":"UTF-8 bytes / 3 estimate for memory payload",**snap.metadata()}

    def task_context(self,question,needed_types,current_instruction="",override_preference=False,token_budget=1000,
                     expand=False,*,scenario="",entity="",strategy="legacy",conflict_ids=None,receipt_options=None,max_age_seconds=0):
        """Assemble narrow contexts across requested types and optional one-hop references."""
        if scenario or entity or strategy!="legacy" or conflict_ids:
            from task_compiler import compile_task
            return compile_task(self,question,needed_types,current_instruction,override_preference,
                                token_budget,expand,scenario or "general",entity,conflict_ids or [],receipt_options,max_age_seconds)
        from retrieval import estimated, recall
        if not 80<=token_budget<=8000 or not 1<=len(needed_types)<=8 or any(k not in TYPES for k in needed_types):
            raise ValueError("valid types and task token budget required")
        if override_preference and not current_instruction.strip():
            raise ValueError("an explicit current instruction is required to suppress past preferences")
        clean(current_instruction)
        context={"current_instruction":current_instruction,"memories":[]}
        if estimated(context)>token_budget:
            raise ValueError("current instruction exceeds the context budget")
        missing=[]
        types=[k for k in dict.fromkeys(needed_types) if k!="preference" or not override_preference]
        snap=self.fresh(offline=True,max_age_seconds=max_age_seconds) if types else None
        head=snap.commit if snap else None
        freshness=snap.freshness if snap else None
        for position,type_ in enumerate(types):
            result=recall(self,question,type_filter=type_,top_k=1,token_budget=token_budget,snapshot=snap)
            if not result["items"]:
                missing.append(type_)
                continue
            memory=result["items"][0]
            count=estimated(context)
            remaining=token_budget-count
            if remaining<48:
                missing.append(type_)
                continue
            # Reserve space for other requested types and optional relation constraints.
            share=min(remaining-8,max(128,remaining//(len(types)-position+int(expand))))
            read=self.read_memory(memory["id"],memory["path"],expected_commit=head,
                                  expected_revision=memory["revision"],token_budget=share,snapshot=snap)
            if read["memory"] and estimated({**context,"memories":[*context["memories"],read["memory"]]})<=token_budget:
                context["memories"].append(read["memory"])
            else:
                missing.append(type_)
        if expand and head:
            seen={m["id"] for m in context["memories"]}
            edges=[edge for m in context["memories"] for edge in m.get("related",[])][:3]
            for edge in edges:
                remaining=token_budget-estimated(context)
                if remaining<80 or edge["target"] in seen:
                    continue
                seen.add(edge["target"])
                linked=self.read_memory(edge["target"],expected_commit=head,sections=[],token_budget=remaining-40,snapshot=snap)
                card=linked["memory"]
                if not card or (override_preference and card["type"]=="preference"):
                    continue
                card={**card,"relation":edge}
                if estimated({**context,"memories":[*context["memories"],card]})<=token_budget:
                    context["memories"].append(card)
        return {**context,"commit":head,"freshness":freshness,"missing_types":missing,"estimated_tokens":estimated(context),
                "budget_method":"UTF-8 bytes / 3 estimate for current instruction and memories"}

    def recall(self,question,type_filter="",domain="",top_k=3,token_budget=550,include_history=False,*,max_age_seconds=0):
        from retrieval import recall
        return recall(self,question,type_filter,domain,top_k,token_budget,include_history,max_age_seconds=max_age_seconds)

    def feedback(self,scenario,outcome,memory_ids,request_id,offrecord=False):
        if offrecord:
            return {"status":"offrecord"}
        if outcome not in {"helpful","wrong","missing","noise"} or not 1<=len(scenario.strip())<=500:
            raise ValueError("invalid feedback")
        if not re.fullmatch(r"[a-zA-Z0-9-]{12,80}",request_id) or len(memory_ids)>20:
            raise ValueError("stable feedback request ID and at most 20 memory IDs required")
        item = clean({"schema_version":VERSION,"scenario":scenario.strip(),"outcome":outcome,
                      "memory_ids":sorted({checked_id(i,"m") for i in memory_ids}),"request_id":request_id})
        path = "feedback/f-"+hashlib.sha256(request_id.encode()).hexdigest()[:32]+".json"
        saved = self.cache.stage(path,{**item,"at":stamp()})
        if {k:v for k,v in saved.items() if k!="at"}!=item:
            raise Conflict("feedback request ID already used with different content")
        return self.deliver_feedback(path,saved)

    def feedback_report(self,limit=30,after="",outcome="",snapshot=None):
        """Bound feedback inspection and identify actionable misses or outdated memories."""
        if not 1<=limit<=50 or outcome not in {"","helpful","wrong","missing","noise"}:
            raise ValueError("invalid feedback filter")
        snap=snapshot or self.fresh()
        paths=[p for p in self.remote.paths(snap.commit,"feedback/") if p>after]
        snap.stage_reads(paths[:limit])
        rows,counts,actionable=[],{},[]
        for path in paths[:limit]:
            item=snap.read(path)
            if not isinstance(item,dict) or item.get("outcome") not in {"helpful","wrong","missing","noise"}:
                raise ValueError("invalid feedback record")
            if outcome and item["outcome"]!=outcome:
                continue
            counts[item["outcome"]]=counts.get(item["outcome"],0)+1
            rows.append({"path":path,**item})
            if item["outcome"]!="helpful":
                actionable.append({"path":path,"memory_ids":item["memory_ids"],"scenario":item["scenario"],
                     "review_hint":{"wrong":"check evidence and validity; consider a correction candidate",
                                    "missing":"reproduce the query, compare domain coverage or request a candidate",
                                    "noise":"inspect tags, domain fit and ranking"}[item["outcome"]]})
        return {"counts_for_page":counts,"items":rows,"recheck":actionable,
                "next_after":paths[limit-1] if len(paths)>limit else None,**snap.metadata()}

    def deliver_feedback(self,path,item):
        try:
            for _ in range(4):
                snap = self.fresh()
                found = snap.read(path)
                if found is not None:
                    if {k:v for k,v in found.items() if k!="at"}!={k:v for k,v in item.items() if k!="at"}:
                        raise Conflict("feedback request ID already used with different content")
                    self.cache.sent(path)
                    return {"status":"duplicate","commit":snap.commit}
                try:
                    commit = self.remote.apply(snap.commit,{path:item},"memory: add recall feedback")
                    self.cache.sent(path)
                    return {"status":"synced","commit":commit}
                except Conflict:
                    continue
        except Unavailable:
            pass
        return {"status":"pending_sync"}
