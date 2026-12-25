"""Source storage. Administrative writes require the admin entrypoint.

The role is a process convention, as in Service.review, not GitHub ACL.
Raw source payloads are fetched directly at the pinned commit, not cached.
"""
from copy import deepcopy
from repository import Conflict, PrivateRepositoryRequired, Unavailable, stamp
from retrieval import catalog_index
from shared_memory import SCHEMAS, current_path, history_path, validate
from task_compiler import applicable, confirmation_allows
from source_material import (VERSION, SID, PID, MID, sha, string, integer, fields,
    canonical, digest, propose, verify_proposal, verify_record, verified_body,
    admission_plan, attachment_plan, evidence_payload, pending_path, record_path,
    blob_path, link_path)

MAX_PAGE = 40
MAX_SCAN = 120
MAX_SHARD_BYTES = 240000


def state_path(sid):
    return "sources/state/" + sha(sid, SID) + ".json"


def original_path(pid):
    return "inbox/source-original/" + sha(pid, PID) + ".json"


def processed_path(pid):
    return "inbox/source-processed/" + sha(pid, PID) + ".json"


def reverse_path(sid):
    return "sources/reverse/" + sha(sid, SID) + ".json"


def shard_path(sid):
    return "sources/index/" + sha(sid, SID)[2:4] + ".json"


def entry(rec):
    return {k: rec[k] for k in ("id", "kind", "title", "representation", "tags", "domains")} | {"time":rec["locator"]["time"]}


def bounded(value, budget):
    integer(budget, 32)
    if budget > 8000:
        raise ValueError("source budget too large")
    if len(canonical(value)) > budget*3:
        return {"status":"not_delivered","reason":"budget"}
    return value


class SourceService:
    def __init__(self, service, *, admin=False, read_only=False):
        if admin and read_only:
            raise ValueError("admin and read-only are mutually exclusive")
        self.service, self.remote = service, service.remote
        self.admin, self.read_only = admin, read_only

    def fresh(self, expected=""):
        snap = self.service.fresh()
        if snap.freshness != "fresh":
            raise Unavailable("source operations require a fresh snapshot")
        if expected and expected != snap.commit:
            raise Conflict("source snapshot changed")
        return snap

    def read(self,snap,path):
        # Proposals, evidence payloads and audit events always go straight to GitHub.
        if path.startswith(("sources/index/", "sources/records/", "sources/reverse/",
                            "sources/state/", "sources/links/")):
            return deepcopy(snap.document(path))
        return self.remote.read(snap.commit,path)

    def admin_snapshot(self,expected):
        if not self.admin or self.read_only:
            raise ValueError("source administrative entrypoint required")
        if not expected:
            raise ValueError("expected_commit required")
        return self.fresh(expected)

    def immutable(self,snap,changes,path,value):
        existing = changes[path] if path in changes else self.read(snap,path)
        if existing is not None and existing != value:
            raise Conflict("immutable source object differs")
        if existing is None:
            changes[path] = value

    def commit(self,snap,changes,message):
        if not changes:
            return snap.commit
        return self.remote.apply(snap.commit,changes,message)

    def submit(self,item,offrecord=False):
        if offrecord:
            return {"status":"offrecord"}
        if self.read_only:
            raise ValueError("source writes disabled")
        p = propose(item)
        if not SCHEMAS["source-layer"].is_valid(p):
            raise ValueError("invalid source proposal schema")
        pid = p["id"]
        for _ in range(4):
            snap = self.fresh()
            done = self.read(snap,processed_path(pid))
            pending = self.read(snap,pending_path(pid))
            if done is not None:
                original = self.read(snap,original_path(pid))
                if verify_proposal(original) != p or done.get("proposal_id") != pid:
                    raise Conflict("processed proposal integrity mismatch")
                if pending is not None:
                    if verify_proposal(pending) != p:
                        raise Conflict("duplicate pending differs")
                    return {"status":"processed_duplicate_pending","id":pid,**snap.metadata()}
                return {"status":"already_processed","id":pid,**snap.metadata()}
            if pending is not None:
                if verify_proposal(pending) != p:
                    raise Conflict("proposal integrity mismatch")
                return {"status":"duplicate","id":pid,**snap.metadata()}
            try:
                commit=self.commit(snap,{pending_path(pid):p},"source: submit proposal")
            except Conflict:
                continue
            return self._verify_submission(p, commit)
        raise Conflict("source submission contention; retry same item")

    def _verify_submission(self, proposal, commit):
        """Verify the actual commit and the current queue. Never replay an uncertain write here."""
        pid = proposal["id"]
        receipt = {"id": pid, "commit": commit, "verified": False,
                   "status": "pending_verification"}
        try:
            now = self.fresh()
            stored = self.remote.read(commit, pending_path(pid))
            if verify_proposal(stored) != proposal:
                raise ValueError("content mismatch")
            pending = stored if now.commit == commit else self.read(now, pending_path(pid))
            processed = self.read(now, processed_path(pid))
            if pending is not None and verify_proposal(pending) != proposal:
                raise ValueError("pending mismatch")
            if processed is not None:
                original = self.read(now, original_path(pid))
                if processed.get("proposal_id") != pid or verify_proposal(original) != proposal:
                    raise ValueError("processed record mismatch")
                status = "already_processed" if pending is None else "processed_duplicate_pending"
            elif pending is not None:
                status = "synced"
            else:
                raise ValueError("missing proposal")
        except PrivateRepositoryRequired:
            return {**receipt, "reason":"private_access_not_verified"}
        except Unavailable:
            return {**receipt, "reason":"readback_unavailable"}
        except (ValueError, KeyError, TypeError, AttributeError):
            return {**receipt, "reason":"readback_mismatch"}
        return {**receipt, "status":status, "verified":True,
                "checked_commit":now.commit, "proposal_sha256":pid[3:]}

    def list_pending(self,after="",limit=15,token_budget=3000):
        if not self.admin:
            raise ValueError("source administrative entrypoint required")
        integer(limit)
        if limit>MAX_PAGE:
            raise ValueError("page too large")
        if after:
            sha(after,PID)
        snap=self.fresh()
        paths=self.remote.paths(snap.commit,"inbox/source-pending/")
        ids=[p.rsplit("/",1)[-1][:-5] for p in paths]
        ids=sorted(sha(pid,PID) for pid in ids if pid>after)
        snap.stage_reads(pending_path(pid) for pid in ids[:limit])
        result={"status":"available","items":[],"next_after":after,"limited":False,**snap.metadata()}
        for pid in ids[:limit]:
            path=pending_path(pid)
            p=verify_proposal(snap.read(path) if hasattr(self.remote,"read_many") else self.read(snap,path))
            if p["id"]!=pid:
                raise ValueError("source proposal pointer mismatch")
            row={"id":pid,**{k:v for k,v in p["item"].items() if k!="body"}}
            trial={**result,"items":[*result["items"],row],"next_after":pid}
            if bounded(trial,token_budget)["status"]=="not_delivered":
                result["limited"]=True
                break
            result=trial
        result["limited"]=result["limited"] or len(result["items"])<len(ids)
        return bounded(result,token_budget)

    def read_pending(self,pid,expected_commit,token_budget=8000,start_line=None,end_line=None):
        snap=self.admin_snapshot(expected_commit)
        p=verify_proposal(self.read(snap,pending_path(pid)))
        if p["id"]!=pid:
            raise ValueError("source proposal pointer mismatch")
        # A provisional record for bounded rendering only, not an admission.
        plan=admission_plan(p,{"proposal_id":pid,"reviewer":"preview",
             "authorization_ref":p["item"]["authorization_ref"],"decision":"admit"})
        rec=plan["record"]
        blob=plan["changes"].get(blob_path(rec["payload_sha256"])) if rec["payload_sha256"] else None
        result=evidence_payload(rec,blob,token_budget=token_budget,start_line=start_line,end_line=end_line)
        return bounded({**result,"proposal_id":pid,"admission":"pending_preview",**snap.metadata()},token_budget)

    def card(self,snap,mid,revision,include_history=False):
        sha(mid,MID)
        integer(revision)
        # Cache only routing metadata already cached by the memory service.
        if not hasattr(snap,"_source_card_cache"):
            snap._source_card_cache={}
        key=(mid,revision,include_history)
        if key in snap._source_card_cache:
            return snap._source_card_cache[key]
        catalog=catalog_index(snap)
        if catalog is None:
            raise Unavailable("missing memory catalog")
        row=catalog.by_id.get(mid)
        if not row:
            return None
        current=snap.document(current_path(row),"memory")
        if current is None:
            raise Unavailable("current memory missing")
        if current["id"]!=mid or current["revision"]!=row["revision"] or current_path(current)!="memory/"+row["type"]+"/"+mid+".json":
            raise ValueError("memory pointer mismatch")
        # A historical revision never bypasses current confirmation.
        if not confirmation_allows(current) or not include_history and not applicable(current):
            return None
        if revision==current["revision"]:
            snap._source_card_cache[key]=current
            return current
        if not include_history:
            return None
        card=self.read(snap,history_path(mid,revision))
        if card is None:
            return None
        validate("memory",card)
        if card["id"]!=mid or card["revision"]!=revision:
            raise ValueError("historical memory pointer mismatch")
        result=card if confirmation_allows(card) else None
        snap._source_card_cache[key]=result
        return result

    def get(self,snap,sid):
        rec=self.read(snap,record_path(sid))
        if rec is None:
            return None,None
        verify_record(rec)
        if rec["id"]!=sid:
            raise ValueError("source pointer mismatch")
        state=self.read(snap,state_path(sid))
        fields(state,"source_id status standalone authorization_ref")
        if state["source_id"]!=sid or state["status"] not in {"active","withdrawn"} or type(state["standalone"]) is not bool or state["authorization_ref"]!=rec["authorization_ref"]:
            raise ValueError("invalid source state")
        return rec,state

    def edges(self,snap,sid,verify_links=True):
        rows=self.read(snap,reverse_path(sid))
        if rows is None:
            raise Unavailable("source reverse index missing; rebuild required")
        fields(rows,"source_id links")
        if rows["source_id"]!=sid or not isinstance(rows["links"],list) or len(rows["links"])>MAX_SCAN:
            raise ValueError("invalid source reverse index")
        seen=set()
        for edge in rows["links"]:
            fields(edge,"source_id memory_id revision relation evidence_range")
            if edge["source_id"]!=sid or edge["relation"] not in {"supports","context","contradicts","derived_from"}:
                raise ValueError("invalid source link")
            path=link_path(edge["memory_id"],edge["revision"],sid)
            rng=edge["evidence_range"]
            if rng is not None and (not isinstance(rng,list) or len(rng)!=2 or integer(rng[0])>integer(rng[1])):
                raise ValueError("invalid evidence range")
            if path in seen or verify_links and self.read(snap,path)!=edge:
                raise ValueError("source link index mismatch")
            seen.add(path)
        return rows["links"]

    def link_changes(self,snap,changes,rec,mid,rev,relation,edges,evidence_range=None):
        if self.card(snap,mid,rev,include_history=True) is None:
            raise ValueError("link requires an existing confirmed memory revision")
        path,edge=next(iter(attachment_plan(rec,mid,rev,relation,evidence_range).items()))
        if evidence_range is not None:
            p=blob_path(rec["payload_sha256"])
            body=verified_body(rec,changes[p] if p in changes else self.read(snap,p))
            if evidence_range[1]>len(body.splitlines(keepends=True)):
                raise ValueError("evidence range exceeds stored payload")
        self.immutable(snap,changes,path,edge)
        if edge not in edges:
            edges.append(edge)
        edges.sort(key=lambda e:(e["memory_id"],e["revision"],e["relation"]))
        if len(edges)>MAX_SCAN or len(canonical(edges))>MAX_SHARD_BYTES:
            raise ValueError("reverse index exceeds cap")
        changes[reverse_path(rec["id"])]={"source_id":rec["id"],"links":edges}

    def review(self,pid,expected_commit,decision,reviewer,authorization_ref,standalone=False,links=None):
        snap=self.admin_snapshot(expected_commit)
        if decision not in {"admit","reject"} or type(standalone) is not bool:
            raise ValueError("invalid source review decision")
        string(reviewer,200)
        string(authorization_ref)
        if self.read(snap,processed_path(pid)) is not None:
            raise Conflict("source proposal already processed")
        p=verify_proposal(self.read(snap,pending_path(pid)))
        if p["id"]!=pid or p["item"]["authorization_ref"]!=authorization_ref:
            raise ValueError("source review scope mismatch")
        links=links or []
        if not isinstance(links,list) or len(links)>MAX_PAGE:
            raise ValueError("too many initial source links")
        if decision=="reject" and (standalone or links):
            raise ValueError("rejected sources cannot be exposed")
        changes={}
        self.immutable(snap,changes,original_path(pid),p)
        changes[pending_path(pid)]=None
        sid=None
        if decision=="admit":
            plan=admission_plan(p,{"proposal_id":pid,"reviewer":reviewer,
                "authorization_ref":authorization_ref,"decision":"admit"})
            sid,rec=plan["source_id"],plan["record"]
            for path,value in plan["changes"].items():
                self.immutable(snap,changes,path,value)
            prior,oldstate=self.get(snap,sid)
            if prior is not None:
                if oldstate["status"]!="active" or oldstate["standalone"]!=standalone:
                    raise Conflict("source state differs; use explicit administrative action")
                edges=self.edges(snap,sid)
            else:
                edges=[]
                changes[state_path(sid)]={"source_id":sid,"status":"active","standalone":standalone,
                                          "authorization_ref":authorization_ref}
            changes[reverse_path(sid)]={"source_id":sid,"links":edges}
            if standalone and links:
                raise ValueError("standalone approval and initial links are mutually exclusive")
            for link in links:
                if type(link) is not dict:
                    raise ValueError("invalid link")
                link={"evidence_range":None,**link}
                fields(link,"memory_id revision relation evidence_range")
                self.link_changes(snap,changes,rec,link["memory_id"],link["revision"],link["relation"],edges,link["evidence_range"])
            rows=self.read(snap,shard_path(sid)) or {}
            if not isinstance(rows,dict) or sid in rows and rows[sid]!=entry(rec):
                raise ValueError("source index mismatch")
            rows[sid]=entry(rec)
            if len(canonical(rows))>MAX_SHARD_BYTES:
                raise ValueError("source index shard exceeds cap")
            changes[shard_path(sid)]=rows
        changes[processed_path(pid)]={"proposal_id":pid,"source_id":sid,"decision":decision,
            "reviewer":reviewer,"authorization_ref":authorization_ref,"identity_basis":"self_reported","at":stamp()}
        commit=self.commit(snap,changes,"source: administrative review")
        return {"status":decision,"source_id":sid,"id":pid,"commit":commit}

    def attach(self,sid,mid,revision,relation,expected_commit,reviewer,authorization_ref,evidence_range=None):
        snap=self.admin_snapshot(expected_commit)
        string(reviewer,200)
        rec,state=self.get(snap,sid)
        if rec is None or state["status"]!="active" or authorization_ref!=rec["authorization_ref"]:
            raise ValueError("source is unavailable or authorization does not match")
        changes={}
        self.link_changes(snap,changes,rec,mid,revision,relation,self.edges(snap,sid),evidence_range)
        if state["standalone"]:
            changes[state_path(sid)]={**state,"standalone":False}
        event={"source_id":sid,"memory_id":mid,"revision":revision,"relation":relation,"evidence_range":evidence_range,
               "reviewer":reviewer,"authorization_ref":authorization_ref,"decision":"attach","identity_basis":"self_reported"}
        self.immutable(snap,changes,"sources/events/"+digest(canonical(event))+".json",event)
        commit=self.commit(snap,changes,"source: attach evidence")
        return {"status":"attached","commit":commit}

    def set_state(self,sid,status,expected_commit,reviewer,authorization_ref,reason):
        snap=self.admin_snapshot(expected_commit)
        string(reviewer,200)
        string(reason,500)
        if status not in {"active","withdrawn"}:
            raise ValueError("invalid source state")
        rec,state=self.get(snap,sid)
        if rec is None or authorization_ref!=rec["authorization_ref"]:
            raise ValueError("source is unavailable or authorization does not match")
        if state["status"]==status:
            return {"status":"no_change",**snap.metadata()}
        event={"source_id":sid,"before":state["status"],"after":status,
               "reviewer":reviewer,"authorization_ref":authorization_ref,"reason":reason,
               "identity_basis":"self_reported","at":stamp()}
        changes={state_path(sid):{**state,"status":status}}
        self.immutable(snap,changes,"sources/events/"+digest(canonical(event))+".json",event)
        commit=self.commit(snap,changes,"source: change access state")
        return {"status":status,"commit":commit}

    def _prefetch_access(self,snap,ids,mid="",revision=0):
        if not ids or not hasattr(self.remote,"read_many"):
            return
        snap.prefetch(path(sid) for sid in ids for path in (record_path,state_path,reverse_path))
        # Use reverse edges only for staging. allowed() still verifies state, forward edge,
        # current confirmation and the requested revision for each returned source.
        paths=set()
        for sid in ids:
            rec,state=self.get(snap,sid)
            if not rec or state["status"]!="active":
                continue
            for edge in self.edges(snap,sid,verify_links=False):
                ident,rev=edge["memory_id"],edge["revision"]
                if mid and (ident!=mid or rev!=revision):
                    continue
                catalog=catalog_index(snap)
                if catalog is None:
                    raise Unavailable("missing memory catalog")
                row=catalog.by_id.get(ident)
                if row:
                    paths.add(current_path(row))
                    paths.add(link_path(ident,rev,sid))
                if len(paths)>=MAX_SCAN:
                    break
            if len(paths)>=MAX_SCAN:
                break
        snap.prefetch(sorted(paths))

    def allowed(self,snap,sid,mid="",revision=0,include_history=False,explore=False):
        if not mid and revision:
            raise ValueError("revision requires a memory ID")
        rec,state=self.get(snap,sid)
        if rec is None or state["status"]!="active":
            return None
        edges=self.edges(snap,sid,verify_links=False)
        # No standalone back door for sources associated with memories.
        if mid:
            if self.card(snap,mid,revision,include_history) is None:
                return None
            return rec if any(e["memory_id"]==mid and e["revision"]==revision and
                              self.read(snap,link_path(mid,revision,sid))==e for e in edges) else None
        if explore:
            if state["standalone"] and not edges:
                return rec
            # Explicit source exploration can find linked sources without knowing a card ID.
            # At least one linked revision must pass the same card gate.
            if any(self.card(snap,e["memory_id"],e["revision"],include_history) is not None and
                   self.read(snap,link_path(e["memory_id"],e["revision"],sid))==e for e in edges):
                return rec
        return None

    def read_source(self,sid,expected_commit,mid="",revision=0,include_history=False,
                    explore=False,token_budget=1600,start_line=None,end_line=None):
        if not expected_commit:
            raise ValueError("expected_commit required")
        snap=self.fresh(expected_commit)
        if not mid and revision:
            raise ValueError("revision requires a memory ID")
        if not mid and not explore:
            return {"status":"unavailable"}
        self._prefetch_access(snap,[sid],mid,revision)
        rec=self.allowed(snap,sid,mid,revision,include_history,explore)
        if rec is None:
            return {"status":"unavailable"}
        blob=self.read(snap,blob_path(rec["payload_sha256"])) if rec["payload_sha256"] else None
        if rec["payload_sha256"] and blob is None:
            return {"status":"unavailable","reason":"payload missing"}
        result=evidence_payload(rec,blob,token_budget=token_budget,start_line=start_line,end_line=end_line)
        return bounded({**result,**snap.metadata()},token_budget)

    def list_for_memory(self,mid,revision,expected_commit,include_history=False,offset=0,limit=15,token_budget=1600):
        if not expected_commit:
            raise ValueError("expected_commit required")
        integer(limit)
        integer(offset,0)
        if limit>MAX_PAGE:
            raise ValueError("page too large")
        snap=self.fresh(expected_commit)
        if self.card(snap,mid,revision,include_history) is None:
            return {"status":"unavailable"}
        prefix="sources/links/"+sha(mid,MID)+"/"+str(integer(revision))+"/"
        ids=sorted(sha(p.rsplit("/",1)[-1][:-5],SID) for p in self.remote.paths(snap.commit,prefix))
        result={"status":"available","items":[],"next_offset":offset,"limited":False,**snap.metadata()}
        self._prefetch_access(snap,ids[offset:offset+limit],mid,revision)
        for sid in ids[offset:offset+MAX_SCAN]:
            rec=self.allowed(snap,sid,mid,revision,include_history)
            if rec:
                row=entry(rec)
                trial={**result,"items":[*result["items"],row],"next_offset":result["next_offset"]+1}
                if len(result["items"])>=limit or bounded(trial,token_budget)["status"]=="not_delivered":
                    break
                result=trial
            else:
                result["next_offset"]+=1
        result["limited"]=result["next_offset"]<len(ids)
        return bounded(result,token_budget)

    def _directory(self,snap):
        """Load the metadata shards once per commit. Preserve the stable (shard, ID) cursor."""
        paths=sorted(self.remote.paths(snap.commit,"sources/index/"))
        for path in paths:
            shard=path.rsplit("/",1)[-1]
            if len(shard)!=7 or shard[2:]!=".json" or any(c not in "0123456789abcdef" for c in shard[:2]):
                raise ValueError("invalid source shard")
        snap.prefetch(paths)
        entries=[]
        for path in paths:
            shard=snap.document(path)
            if not isinstance(shard,dict) or len(canonical(shard))>MAX_SHARD_BYTES:
                raise ValueError("invalid source shard")
            for sid,row in sorted(shard.items()):
                if shard_path(sid)!=path:
                    raise ValueError("misrouted source index")
                text=" ".join(str(v) for v in row.values()).casefold()
                entries.append((sid,row,text))
        return entries

    def search(self,query,expected_commit,mid="",revision=0,include_history=False,
               explore=False,offset=0,limit=15,token_budget=1600):
        return self._search([query],expected_commit,mid,revision,include_history,explore,
                            offset,limit,token_budget,grouped=False)

    def search_batch(self,queries,expected_commit,mid="",revision=0,include_history=False,
                     explore=False,offset=0,limit=40,token_budget=4000):
        """One fresh, permission-checked page, with matched query positions per source."""
        return self._search(queries,expected_commit,mid,revision,include_history,explore,
                            offset,limit,token_budget,grouped=True)

    def _search(self,queries,expected_commit,mid,revision,include_history,explore,
                offset,limit,token_budget,*,grouped):
        if not expected_commit:
            raise ValueError("expected_commit required")
        if not isinstance(queries,list) or not 1<=len(queries)<=MAX_SCAN:
            raise ValueError("expected 1–120 queries")
        terms=[string(query,300).casefold().split() for query in queries]
        integer(limit)
        integer(offset,0)
        if limit>MAX_PAGE:
            raise ValueError("page too large")
        snap=self.fresh(expected_commit)
        if not mid and revision:
            raise ValueError("revision requires a memory ID")
        if mid and self.card(snap,mid,revision,include_history) is None:
            return {"status":"unavailable"}
        if not mid and not explore:
            raise ValueError("explicit memory context or independent exploration required")
        result={"status":"available","items":[],"next_offset":offset,"limited":False,
                "mode":"bounded title/type/time/tag/domain lexical search",**snap.metadata()}
        directory=snap.view.once("source-directory",lambda:self._directory(snap))
        page=directory[offset:offset+MAX_SCAN]
        matches={}
        for sid,_,text in page:
            positions=[i for i,words in enumerate(terms) if all(term in text for term in words)]
            if positions:
                matches[sid]=positions
        self._prefetch_access(snap,list(matches)[:limit],mid,revision)
        for sid,row,_ in page:
            if len(result["items"])>=limit:
                break
            if sid in matches:
                rec=self.allowed(snap,sid,mid,revision,include_history,explore)
                if rec:
                    if entry(rec)!=row:
                        raise ValueError("source index mismatch")
                    projected=deepcopy(row)
                    if grouped:
                        projected["query_indices"]=matches[sid]
                    trial={**result,"items":[*result["items"],projected]}
                    if bounded(trial,token_budget)["status"]=="not_delivered":
                        return bounded({**result,"limited":True},token_budget)
                    result=trial
            result["next_offset"]+=1
        result["limited"]=result["next_offset"]<len(directory)
        return bounded(result,token_budget)

    def related_memories(self,sid,expected_commit,mid="",revision=0,include_history=False,explore=False,token_budget=1600):
        """Return only independently deliverable memory revisions for an authorized source."""
        if not expected_commit:
            raise ValueError("expected_commit required")
        snap=self.fresh(expected_commit)
        if self.allowed(snap,sid,mid,revision,include_history,explore) is None:
            return {"status":"unavailable"}
        result={"status":"available","items":[],"limited":False,**snap.metadata()}
        edges=self.edges(snap,sid)
        for edge in edges[:MAX_SCAN]:
            card=self.card(snap,edge["memory_id"],edge["revision"],include_history)
            if card is None:
                continue
            row={"memory_id":card["id"],"revision":card["revision"],"title":card["title"],"relation":edge["relation"],"evidence_range":edge["evidence_range"]}
            trial={**result,"items":[*result["items"],row]}
            if len(result["items"])>=MAX_PAGE or bounded(trial,token_budget)["status"]=="not_delivered":
                result["limited"]=True
                break
            result=trial
        result["limited"]=result["limited"] or len(edges)>MAX_SCAN
        return bounded(result,token_budget)

    def rebuild_index(self,expected_commit,simulate=True):
        """Rebuild derived shards and reverse edges from validated immutable records."""
        snap=self.admin_snapshot(expected_commit)
        if type(simulate) is not bool:
            raise ValueError("simulate must be boolean")
        records={}
        derived={}
        paths=self.remote.paths(snap.commit,"sources/records/")
        snap.prefetch(paths+[state_path(path.rsplit("/",1)[-1][:-5]) for path in paths])
        payloads=[]
        for path in paths:
            sid=sha(path.rsplit("/",1)[-1][:-5],SID)
            rec,state=self.get(snap,sid)
            if rec is None or path!=record_path(sid):
                raise ValueError("invalid source record path")
            if rec["payload_sha256"]:
                payloads.append(sid)
            else:
                verified_body(rec,None)
            records[sid]=(state,rec,0)
            derived.setdefault(shard_path(sid),{})[sid]=entry(rec)
            derived[reverse_path(sid)]={"source_id":sid,"links":[]}
        # Only this administrative integrity check needs whole payloads. Bound the
        # transient working set and never put source text into the persistent cache.
        for start in range(0,len(payloads),12):
            group=payloads[start:start+12]
            paths=[blob_path(records[sid][1]["payload_sha256"]) for sid in group]
            if hasattr(self.remote,"read_many"):
                batch=self.remote.read_many(snap.commit,paths)
            else:
                batch={path:self.read(snap,path) for path in paths}
            for sid,path in zip(group,paths,strict=True):
                state,rec,_=records[sid]
                verified_body(rec,batch[path])
                records[sid]=(state,rec,len(batch[path]["body"].splitlines(keepends=True)))
        paths=self.remote.paths(snap.commit,"sources/links/")
        snap.prefetch(paths)
        edges=[self.read(snap,path) for path in paths]
        for edge in edges:
            fields(edge,"source_id memory_id revision relation evidence_range")
        snap.stage_reads(history_path(sha(edge["memory_id"],MID),integer(edge["revision"]))
                         for edge in edges)
        for path,edge in zip(paths,edges,strict=True):
            sid=edge["source_id"]
            if sid not in records or path!=link_path(edge["memory_id"],edge["revision"],sid) or edge["relation"] not in {"supports","context","contradicts","derived_from"}:
                raise ValueError("orphan or malformed source link")
            # Retain withdrawn/archived evidence links; never make them deliverable.
            hist=snap.read(history_path(edge["memory_id"],edge["revision"]))
            if hist is None:
                raise ValueError("linked memory revision missing")
            validate("memory",hist)
            if hist["id"]!=edge["memory_id"] or hist["revision"]!=edge["revision"]:
                raise ValueError("linked memory revision mismatch")
            state,rec,line_count=records[sid]
            planned=attachment_plan(rec,edge["memory_id"],edge["revision"],edge["relation"],edge["evidence_range"])
            if planned.get(path)!=edge or edge["evidence_range"] is not None and edge["evidence_range"][1]>line_count:
                raise ValueError("invalid source evidence range")
            if state["standalone"]:
                raise ValueError("standalone source has links; administrative repair required")
            derived[reverse_path(sid)]["links"].append(edge)
        for path,row in derived.items():
            if path.startswith("sources/reverse/"):
                row["links"].sort(key=lambda e:(e["memory_id"],e["revision"],e["relation"]))
                if len(row["links"])>MAX_SCAN:
                    raise ValueError("source link count exceeds cap")
            if len(canonical(row))>MAX_SHARD_BYTES:
                raise ValueError("derived source shard exceeds cap")
        old=set(self.remote.paths(snap.commit,"sources/index/"))|set(self.remote.paths(snap.commit,"sources/reverse/"))
        snap.prefetch(derived)
        changes={path:value for path,value in derived.items() if self.read(snap,path)!=value}
        changes.update({path:None for path in old-set(derived)})
        if simulate:
            return {"status":"preview","sources":len(records),"changed_files":len(changes),**snap.metadata()}
        if changes:
            audit={"decision":"rebuild_source_index","previous_commit":snap.commit,"at":stamp()}
            changes["sources/events/"+digest(canonical(audit))+".json"]=audit
        commit=self.commit(snap,changes,"source: rebuild derived index")
        return {"status":"rebuilt","sources":len(records),"changed_files":len(changes),"commit":commit}


    def reconcile_proposal(self,pid,expected_commit,reviewer):
        """Remove only an exact replay after a GitHub-only non-atomic submission."""
        snap=self.admin_snapshot(expected_commit)
        string(reviewer,200)
        done=self.read(snap,processed_path(pid))
        pending=self.read(snap,pending_path(pid))
        if done is None or pending is None:
            return {"status":"no_change",**snap.metadata()}
        original=verify_proposal(self.read(snap,original_path(pid)))
        if done.get("proposal_id")!=pid or original["id"]!=pid or verify_proposal(pending)!=original:
            raise Conflict("duplicate source proposal is not identical")
        event={"proposal_id":pid,"decision":"reconcile_duplicate_pending","reviewer":reviewer,
               "previous_commit":snap.commit,"identity_basis":"self_reported","at":stamp()}
        changes={pending_path(pid):None}
        self.immutable(snap,changes,"sources/events/"+digest(canonical(event))+".json",event)
        commit=self.commit(snap,changes,"source: reconcile duplicate proposal")
        return {"status":"reconciled","commit":commit}
