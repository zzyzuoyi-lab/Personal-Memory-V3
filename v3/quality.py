"""Bounded observations, not a ranking or a causal score."""
from collections import Counter
from datetime import datetime,timezone
from pathlib import Path

from context_rules import producer_for
from shared_memory import processed_path,rfc3339,validate,verified_candidate


def quality_report(service,since,until,limit=40):
    if not 1<=limit<=80 or not rfc3339(since) or not rfc3339(until):
        raise ValueError("provide a valid time window and limit 1–80")
    start,end=(datetime.fromisoformat(t).astimezone(timezone.utc) for t in (since,until))
    if start>=end:
        raise ValueError("time window must be increasing")
    snap=service.fresh()
    paths=sorted(set(service.remote.paths(snap.commit,"inbox/original/"))
                 |set(service.remote.paths(snap.commit,"inbox/pending/")),
                 key=lambda p:(Path(p).stem,"/original/" not in p))
    selected={}
    for path in paths:
        selected.setdefault(Path(path).stem,path)
    groups={}
    failures=[]
    sampled=0
    extra=Counter()
    receipts={}
    for path in service.remote.paths(snap.commit,"receipts/"):
        parts=path.split("/")
        if len(parts)==3 and parts[-1].startswith("p-"):
            receipts.setdefault(parts[1],[]).append(path)
    sample=list(selected.items())[:limit]
    snap.stage_reads(p for ident,path in sample for p in (path,processed_path(ident)))
    for ident,path in sample:
        item=verified_candidate(snap.read(path),ident)
        when=datetime.fromisoformat(item["submitted_at"]).astimezone(timezone.utc)
        if not start<=when<end:
            continue
        sampled+=1
        producer=producer_for(item)
        key=(producer["agent_id"],producer["client"],producer["model"] or "unknown",item["type"])
        stats=groups.setdefault(key,Counter())
        stats["distinct_candidates"]+=1
        for p in receipts.get(ident,[])[:20]:
            entry=snap.read(p)
            if not entry or entry.get("candidate_id")!=ident or not rfc3339(entry.get("at")):
                continue
            at=datetime.fromisoformat(entry["at"]).astimezone(timezone.utc)
            if not start<=at<end:
                continue
            contributor=entry["producer"]
            extra[(contributor["agent_id"],contributor["client"],contributor["model"] or "unknown")]+=1
        disposition=snap.read(processed_path(ident))
        if disposition:
            validate("event",disposition)
            if disposition["candidate_id"]!=ident:
                raise ValueError("invalid disposition binding")
            stats["processed"]+=1
            stats[disposition["action"].lower()]+=1
            issue=disposition["assessment"].get("issue")
            if issue not in {None,"none"}:
                stats["reviewer_flag_"+issue]+=1
                if len(failures)<5:
                    failures.append({"id":ident,"event":disposition["id"],"issue":issue,
                                     "observation_basis":"recorded reviewer finding"})
        else:
            stats["pending"]+=1
            if snap.read(f"inbox/review/{ident}.json"):
                stats["needs_review"]+=1
    return {"window":[since,until],"distinct_sample":sampled,"inspected_cap":limit,
            "total_indexed_candidates":len(selected),"sample_limited":len(selected)>limit,
            "groups":[{"agent":a,"client":c,"model":m,"type":t,**values} for (a,c,m,t),values in groups.items()],
            "recorded_failures":failures,
            "duplicate_contributions":[{"agent":a,"client":c,"model":m,"count":n} for (a,c,m),n in extra.items()],
            "call_feedback_sample_unfiltered":service.feedback_report(limit=min(limit,50),snapshot=snap)["counts_for_page"],
            "sampling_order":"canonical IDs first limited, then UTC filter; up to 20 sorted receipts per sampled candidate",
            "notes":"Samples count canonical original IDs once; contributions are extra recorded receipts, not independent evidence. "
                    "The separate feedback page is not filtered by this time window. Producer cannot verify model identity. "
                    "Reviewer findings and bounded feedback are not causal quality measures or missed-selection estimates.",
            **snap.metadata()}
