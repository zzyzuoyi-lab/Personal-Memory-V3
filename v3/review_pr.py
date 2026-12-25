"""Review-only GitHub proposals. Formal writes continue through Service.review CAS."""
import re
import uuid

from context_rules import ADMISSION,context_state,digest,producer_for
from repository import OID,REPO,Conflict,GitHub,stamp
from shared_memory import (candidate_material,checked_id,clean,current_path,pending_path,
                           processed_path,rfc3339,validate,verified_candidate)


def git_receipt(remote,ident,path,commit):
    """A pinned matching snapshot proves the blob; it need not be its introducing commit."""
    remote.private()
    checked_id(ident,"c")
    if path not in {pending_path(ident),f"inbox/original/{ident}.json"} or not OID.fullmatch(commit):
        raise ValueError("candidate path and full commit SHA required")
    tip=remote.head()
    ancestry=remote.request(f"{remote.base}/compare/{commit}...{tip}?per_page=1")
    if ancestry.get("status") not in {"identical","ahead"}:
        raise ValueError("receipt commit does not belong to the configured data ref")
    item=verified_candidate(remote.read(commit,path),ident)
    data=remote.request(f"{remote.base}/commits/{commit}")
    if data["sha"]!=commit:
        raise ValueError("commit identity mismatch")
    from urllib.parse import quote
    packed=remote.request(f"{remote.base}/contents/{quote(path,safe='/')}?ref={commit}")
    if packed.get("type")!="file" or not OID.fullmatch(packed.get("sha","")):
        raise ValueError("candidate blob identity unavailable")
    verification=data.get("commit",{}).get("verification") or {}
    return {"repository":REPO,"ref":remote.ref,"basis":"content_snapshot",
            "candidate_id":ident,"path":path,"commit":commit,"blob_sha":packed["sha"],
            "author_login":(data.get("author") or {}).get("login"),
            "committer_login":(data.get("committer") or {}).get("login"),
            "signature_verified":verification.get("verified"),
            "verification_reason":verification.get("reason"),"producer":producer_for(item),"checked_at":stamp()}


def snapshot_receipt(service,ident,path,commit):
    value=git_receipt(service.remote,ident,path,commit)
    snap=service.fresh()
    if not snap.read(pending_path(ident)) and not snap.read(processed_path(ident)):
        raise ValueError("receipt candidate absent from the configured ref")
    key=f"receipts/{ident}/g-{digest([commit,path])[:24]}.json"
    if snap.read(key) is None:
        service.remote.apply(snap.commit,{key:clean(value)},"memory: record GitHub receipt")
    return value


def record_duplicate_contribution(service,record,expected_commit):
    """Admin records a GitHub-only client's duplicate as a separate self-report."""
    ident=checked_id(record["id"],"c")
    verified_candidate(record,ident)
    if record["schema_version"]!="3.2":
        raise ValueError("a complete 3.2 producer self-report is required")
    snap=service.fresh()
    if snap.commit!=expected_commit:
        raise Conflict("refresh before recording contribution")
    original=snap.read(f"inbox/original/{ident}.json") or snap.read(pending_path(ident))
    if not original or candidate_material(verified_candidate(original,ident))!=candidate_material(record):
        raise ValueError("contribution does not match an existing candidate")
    producer=producer_for(record)
    def label(p):
        return [p["agent_id"],p["client"],p["model"]]
    if label(producer)==label(producer_for(original)):
        return {"status":"no_change","commit":snap.commit}
    path=f"receipts/{ident}/p-{digest(label(producer))[:24]}.json"
    if snap.read(path):
        return {"status":"no_change","commit":snap.commit,"path":path}
    commit=service.remote.apply(snap.commit,{path:{"candidate_id":ident,"producer":producer,
             "basis":"duplicate self-report","at":stamp()}},"memory: record contribution "+ident)
    return {"status":"synced","commit":commit,"path":path}


def target_state(service,snap,item):
    memory_id=item.get("memory_id") or ""
    if not memory_id:
        if item["action"]!="CREATE" or item.get("expected_revision",0):
            raise ValueError("create requires an empty target and revision")
        return None
    checked_id(memory_id,"m")
    ptr=service.read_catalog(snap).get(memory_id)
    if not ptr or ptr["revision"]!=item.get("expected_revision"):
        raise Conflict("memory target revision changed")
    card=validate("memory",snap.read(current_path(ptr)))
    if card["id"]!=memory_id or card["revision"]!=ptr["revision"]:
        raise Conflict("memory target and catalog differ")
    return {k:card[k] for k in ("summary","applicability","uncertainty","revision")}


def make_proposal(service,items,reviewer,expected_commit):
    if not 1<=len(items)<=5 or len({x["candidate_id"] for x in items})!=len(items):
        raise ValueError("select 1–5 unique proposals")
    if not isinstance(reviewer,dict) or reviewer.get("identity_basis") not in {"self_reported","unknown"}:
        raise ValueError("a separate reviewer self-report is required")
    snap=service.fresh()
    if snap.commit!=expected_commit:
        raise Conflict("refresh before proposing")
    from method_approval import check_submission

    plans=[]
    for item in items:
        if set(item)-{"candidate_id","action","assessment","memory_id","expected_revision","patch","review_context","question"}:
            raise ValueError("unsupported proposal fields")
        ident=checked_id(item["candidate_id"],"c")
        if item["action"] not in ADMISSION or not isinstance(item.get("question"),str) or not item["question"].strip():
            raise ValueError("only explicit admission proposals are supported")
        source=verified_candidate(snap.read(pending_path(ident)),ident)
        if snap.read(processed_path(ident)) is not None or context_state(source)=="needs_context":
            raise Conflict("candidate no longer ready for approval")
        check_submission(source)
        old=target_state(service,snap,item)
        plans.append({**item,"candidate_digest":digest(candidate_material(source).decode()),
                      "patch_digest":digest(item.get("patch") or {}),
                      "preview":{"old":old,"new":{"summary":(item.get("patch") or {}).get("summary",source["summary"]),
                          "applicability":(item.get("patch") or {}).get("applicability",source["applicability"]),
                          "uncertainty":source["uncertainty"]},"evidence_locator":source["source"]["locator"]}})
    return clean({"proposal_id":"r-"+uuid.uuid4().hex,"data_ref":service.remote.ref,
                  "base_commit":snap.commit,"reviewer":reviewer,"created_at":stamp(),"items":plans})


def proposal_ref(proposal_id):
    if not re.fullmatch(r"r-[a-f0-9]{32}",proposal_id):
        raise ValueError("invalid proposal ID")
    return "memory-v3-review-"+proposal_id


def open_review_pr(service,items,reviewer,expected_commit):
    remote=service.remote
    proposal=make_proposal(service,items,reviewer,expected_commit)
    ref=proposal_ref(proposal["proposal_id"])
    path=f"proposals/{proposal['proposal_id']}.json"
    remote.private()
    remote.request(remote.base+"/git/refs",{"ref":"refs/heads/"+ref,"sha":proposal["base_commit"]})
    commit=GitHub(ref,remote.request).apply(proposal["base_commit"],{path:proposal},"memory: propose review")
    body=("Review proposal only. Do not merge it into the formal data ref. Review each item, then apply by CAS.\n\n"
          f"Proposal: {proposal['proposal_id']}\nBase snapshot: {proposal['base_commit']}\n"
          f"Proposal commit: {commit}\nDetails: [{path}](https://github.com/{REPO}/blob/{commit}/{path})")
    remote.private()
    pr=remote.request(remote.base+"/pulls",{"title":f"Memory review {proposal['proposal_id']}",
        "head":ref,"base":remote.ref,"body":body,"draft":True})
    return {"number":pr["number"],"url":pr["html_url"],"commit":commit,
            "proposal_id":proposal["proposal_id"],"digest":digest(proposal)}


def pr_document(service,number,proposal_id,expected_head,proposal_digest,*,allow_closed=False):
    g=service.remote
    g.private()
    pr=g.request(g.base+f"/pulls/{number}")
    if (pr["state"]!="open" and not allow_closed or pr.get("merged") or pr["base"]["ref"]!=g.ref or
            pr["head"]["ref"]!=proposal_ref(proposal_id) or pr["head"]["sha"]!=expected_head or
            any(pr[side]["repo"]["full_name"]!=REPO or pr[side]["repo"].get("private") is not True for side in ("head","base"))):
        raise Conflict("review PR is closed, changed or outside the configured private data ref")
    document=g.read(expected_head,f"proposals/{proposal_id}.json")
    if not document or digest(document)!=proposal_digest or document["data_ref"]!=g.ref or document["proposal_id"]!=proposal_id:
        raise Conflict("proposal does not match the confirmed payload")
    return document


def verify_confirmation(service,row,number,*,ident="",choice="",proposal_digest=""):
    base={"locator","quote","date","basis"}
    fields=base|({"candidate_id","decision","proposal_digest"} if row.get("basis")=="owner_checked" else set())
    if set(row)!=fields or not rfc3339(row["date"]) or not row["quote"].strip():
        raise ValueError("explicit owner confirmation source required")
    basis=row["basis"]
    if basis=="synthetic_fixture":
        if not service.remote.ref.startswith("memory-v3-test-") or not row["locator"].startswith("fixture://"):
            raise ValueError("synthetic confirmation only allowed on test refs")
    elif basis=="owner_checked":
        # The administrator must separately authenticate the person through conversation review.
        # GitHub login/approval/merge status by itself is not that attestation.
        if (row["candidate_id"],row["decision"],row["proposal_digest"])!=(ident,choice,proposal_digest):
            raise ValueError("confirmation is for a different candidate, choice or proposal")
        prefix=f"https://github.com/{REPO}/pull/{number}#issuecomment-"
        if row["locator"].startswith(prefix):
            comment_id=row["locator"][len(prefix):]
            if not comment_id.isdecimal():
                raise ValueError("invalid PR comment locator")
            comment=service.remote.request(service.remote.base+f"/issues/comments/{comment_id}")
            if not comment.get("issue_url","").endswith(f"/repos/{REPO}/issues/{number}") or row["quote"] not in comment.get("body",""):
                raise ValueError("confirmation text does not match a comment on this PR")
        elif not row["locator"].startswith("conversation://"):
            raise ValueError("use a real owner conversation or a comment on the same PR")
    else:
        raise ValueError("a GitHub account or approval status alone does not attest an owner")
    return {k:row[k] for k in ("locator","quote","date")}


def review_pr_receipt(service,number,proposal_id,expected_head,proposal_digest):
    """Read durable CAS outcomes even when close/comment acknowledgement failed."""
    proposal=pr_document(service,number,proposal_id,expected_head,proposal_digest,allow_closed=True)
    snap=service.fresh()
    binding={"id":proposal_id,"head":expected_head,"digest":proposal_digest}
    outcomes={}
    for plan in proposal["items"]:
        ident=plan["candidate_id"]
        current=snap.read(processed_path(ident)) or snap.read(f"inbox/review/{ident}.json")
        if not current:
            outcomes[ident]={"status":"pending"}
        elif current.get("proposal")!=binding:
            outcomes[ident]={"status":"outside_proposal","action":current["action"],"event_id":current["id"]}
        else:
            outcomes[ident]={"status":"recorded","action":current["action"],"event_id":current["id"],
                              "memory_id":current.get("memory_id"),"revision":current.get("revision")}
    return {"proposal_id":proposal_id,"outcomes":outcomes,**snap.metadata()}


def finalize_review_pr(service,number,proposal_id,expected_head,proposal_digest,decisions,close=False):
    g=service.remote
    proposal=pr_document(service,number,proposal_id,expected_head,proposal_digest)
    plans={r["candidate_id"]:r for r in proposal["items"]}
    if not decisions or set(decisions)-plans.keys():
        raise ValueError("select only proposal candidates")
    results={}
    for ident,decision in decisions.items():
        plan=plans[ident]
        choice=decision["decision"]
        if choice not in {"approve","defer","reject"}:
            raise ValueError("unknown per-item choice")
        requested_action={"approve":plan["action"],"defer":"DEFER","reject":"REJECT"}[choice]
        for _ in range(3):
            pr_document(service,number,proposal_id,expected_head,proposal_digest)
            snap=service.fresh()
            done=snap.read(processed_path(ident))
            if done:
                if done.get("proposal")!={"id":proposal_id,"head":expected_head,"digest":proposal_digest}:
                    results[ident]={"status":"conflict","reason":"candidate processed outside this proposal"}
                elif done["action"]!=requested_action:
                    results[ident]={"status":"conflict","reason":"requested choice differs from the recorded decision",
                                    "requested_action":requested_action,"action":done["action"],"event_id":done["id"]}
                else:
                    results[ident]={"status":"already_processed","action":done["action"],"event_id":done["id"]}
                break
            try:
                owner=verify_confirmation(service,decision["confirmation"],number,ident=ident,choice=choice,proposal_digest=proposal_digest)
                pending=verified_candidate(snap.read(pending_path(ident)),ident)
                if digest(candidate_material(pending).decode())!=plan["candidate_digest"] or digest(plan.get("patch") or {})!=plan["patch_digest"]:
                    raise Conflict("changed candidate or patch")
                if choice in {"defer","reject"}:
                    action=choice.upper()
                    prior=snap.read(f"inbox/review/{ident}.json") if action=="DEFER" else None
                    binding={"id":proposal_id,"head":expected_head,"digest":proposal_digest}
                    if prior and prior.get("proposal")==binding and prior["action"]==action:
                        results[ident]={"status":"already_deferred","event_id":prior["id"]}
                        break
                    result=service.review(action,{**plan["assessment"],"decision":"needs_review" if action=="DEFER" else "rejected",
                                          "reason":"Explicit per-item decision; see bound confirmation"},snap.commit,
                        candidate_id=ident,owner_confirmation=owner,reviewer=proposal["reviewer"],proposal=binding)
                    results[ident]={**result,"action":action}
                    break
                target_state(service,snap,plan)
                results[ident]=service.review(plan["action"],plan["assessment"],snap.commit,
                    candidate_id=ident,memory_id=plan.get("memory_id",""),expected_revision=plan.get("expected_revision",0),
                    owner_confirmation=owner,patch=plan.get("patch"),reviewer=proposal["reviewer"],
                    review_context=plan.get("review_context"),
                    proposal={"id":proposal_id,"head":expected_head,"digest":proposal_digest},verify_context=True)
                break
            except ValueError as error:
                results[ident]={"status":"blocked","reason":str(error)}
                break
            except Conflict as error:
                if g.head()==snap.commit:
                    results[ident]={"status":"conflict","reason":str(error)}
                    break
        else:
            results[ident]={"status":"conflict","reason":"data ref kept changing"}
    if close and (set(results)!=set(plans) or any(v["status"] in {"conflict","blocked"} for v in results.values())):
        raise Conflict("cannot close incomplete or conflicted proposal; completed items remain auditable")
    from repository import canonical
    g.private()
    g.request(g.base+f"/issues/{number}/comments",{"body":"Applied via CAS where explicitly approved. Per-item results:\n\n"
               " "+canonical(results).decode()+"\n\nNo GitHub merge was used."})
    if close:
        g.private()
        g.request(g.base+f"/pulls/{number}",{"state":"closed"},method="PATCH")
    return results
