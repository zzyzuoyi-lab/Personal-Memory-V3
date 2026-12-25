"""Optional single-snapshot task compilation for scoped context delivery."""
from delivery import SCENARIOS, delivered
from navigation import locate
from repository import Unavailable
from retrieval import estimated,is_current,recall


def confirmation_allows(card):
    """History does not weaken the same personal confirmation check."""
    personal = card["type"] in {"identity","preference","cognition","trait"}
    required = card["type"]=="trait" or personal and card["origin_type"]=="ai_inference"
    return not required or bool(card["owner_confirmation"])


def applicable(card):
    """Check currentness and provenance at the full-card boundary."""
    from shared_memory import context_state
    return (confirmation_allows(card) and is_current(card)
            and ("context" not in card or context_state(card)=="complete"))


def compile_task(service,question,types,instruction,override,budget,expand,scenario,entity,conflicts,receipt_options,max_age_seconds=0):
    from shared_memory import TYPES,checked_id,clean
    if scenario not in SCENARIOS or not 80<=budget<=8000 or not 1<=len(types)<=8 or any(k not in TYPES for k in types):
        raise ValueError("invalid scenario, types or task budget")
    if len(entity)>120 or len(conflicts)>12:
        raise ValueError("entity or conflict list exceeds bounds")
    if (override or conflicts) and not instruction.strip():
        raise ValueError("explicit current instruction required")
    for ident in conflicts:
        checked_id(ident,"m")
    clean(instruction)
    snap=service.fresh(offline=True,max_age_seconds=max_age_seconds)
    result={"scenario":scenario,"current_instruction":instruction,"memories":[],"groups":{},
            "navigation":[],"missing_types":[],"excluded":{},"mode":"lexical","truncated":False,
            "budget_method":"UTF-8 bytes / 3, response estimate",**snap.metadata()}
    opts=receipt_options
    def package(value):
        wrapped=delivered(value,"task_context",opts,budget,scenario)
        wrapped["estimated_context_tokens"]=estimated(wrapped)
        # Estimate including the metric itself. Tokenization is not attempted.
        wrapped["estimated_context_tokens"]=estimated(wrapped)
        return wrapped
    if estimated(package(result))>budget:
        return {"status":"not_delivered","reason":"response envelope exceeds task budget",
                "estimated_envelope_tokens":estimated(package(result))}
    def add(field,row,group=None):
        trial={**result,field:[*result[field],row]}
        if group:
            trial["groups"]={**result["groups"],group:result["groups"].get(group,0)+1}
        if estimated(package(trial))>budget:
            return False
        result.update(trial)
        return True
    def skipped(reason):
        result["excluded"][reason]=result["excluded"].get(reason,0)+1
    routes=locate(snap,question,entity) if entity else {"active":[],"historical":[],"ambiguous":[],"limited":False}
    if routes["ambiguous"]:
        skipped("ambiguous_entity")
    if routes["limited"]:
        skipped("navigation_limited")
    for item in routes["historical"]:
        if not add("navigation",item):
            skipped("navigation_budget")
    selected_types=[t for t in dict.fromkeys(types) if t!="preference" or not override]
    ranks=[]
    for p,type_ in enumerate(selected_types):
        result_set=recall(service,(question+" "+entity).strip(),type_filter=type_,top_k=8,token_budget=8000,snapshot=snap)
        if result_set["mode"]=="hybrid":
            result["mode"]="hybrid"
        if result_set.get("routing_limited"):
            skipped("routing_limited")
        if result_set.get("truncated"):
            skipped("recall_truncated")
        for why,count in result_set.get("excluded",{}).items():
            result["excluded"][why]=result["excluded"].get(why,0)+count
        # Round-robin across relevant types; several matches per type may survive.
        ranks+= [(i,p,row) for i,row in enumerate(result_set["items"])]
    by_project={k["id"] for k in routes["active"]} if not routes["ambiguous"] else set()
    explicit=[]
    if entity and by_project:
        for pointer in routes["active"]:
            if pointer["id"] in by_project:
                explicit.append((-1,0,pointer))
    seen=set()
    included=set()

    def read(row,linked=False):
        ident=row["id"]
        if ident in seen:
            return
        seen.add(ident)
        if ident in conflicts or override and row.get("type")=="preference":
            skipped("explicit_override")
            return
        if len(result["memories"])>=12:
            skipped("item_limit")
            return
        remaining=budget-estimated(package(result))
        if remaining<42:
            skipped("budget")
            return
        try:
            opened=service.read_memory(ident,row.get("path",""),expected_revision=row.get("revision",0),
                                       token_budget=min(remaining,1800),snapshot=snap,required_scenario=scenario)
        except Unavailable:
            skipped("body_unavailable")
            return
        card=opened["memory"]
        if not card:
            skipped("scenario" if opened.get("reason")=="scenario" else "budget" if opened.get("omitted_budget_fields") else "not_applicable")
            return
        if card["type"]=="preference" and override:
            skipped("explicit_override")
            return
        scoped=[v[9:] for v in card.get("tags",[]) if v.startswith("scenario:")]
        if scoped and scenario not in scoped:
            skipped("scenario")
            return
        from context_rules import known
        if not known(card.get("applicability")):
            skipped("missing_applicability")
            return
        if card["type"]=="preference" and instruction:
            card={**card,"instruction_check":"Use only if compatible with current instruction; semantic conflict not decided"}
        group=("related" if linked else "current_project" if ident in by_project or card["type"]=="project"
                else "stable_context" if card["type"] in {"trait","preference","identity"} else "task_match")
        if not add("memories",{**card,"task_group":group},group):
            skipped("budget")
        else:
            included.add(card["type"])
            if opened.get("omitted_budget_fields"):
                skipped("partial_body")
    for _,_,row in sorted(explicit+ranks,key=lambda item:item[:2]):
        read(row)
    if expand:
        edges=[e for card in list(result["memories"]) for e in card.get("related",[])][:3]
        for edge in edges:
            read({"id":edge["target"]},linked=True)
    result["missing_types"]=[k for k in selected_types if k not in included]
    result["truncated"]=bool(result["excluded"].get("budget") or result["excluded"].get("item_limit")
                             or result["excluded"].get("partial_body") or result["excluded"].get("navigation_budget")
                             or result["excluded"].get("navigation_limited") or result["excluded"].get("routing_limited")
                             or result["excluded"].get("recall_truncated"))
    final=package(result)
    # Diagnostics must not push an otherwise admissible envelope over budget.
    while estimated(final)>budget and (result["memories"] or result["navigation"]):
        if result["navigation"]:
            result["navigation"].pop()
        else:
            result["memories"].pop()
            result["groups"]={}
            for c in result["memories"]:
                group=c["task_group"]
                result["groups"][group]=result["groups"].get(group,0)+1
            result["missing_types"]=[k for k in selected_types if k not in {c["type"] for c in result["memories"]}]
        result["truncated"]=True
        skipped("budget")
        final=package(result)
    return final if estimated(final)<=budget else {"status":"not_delivered","reason":"response envelope exceeds task budget"}
