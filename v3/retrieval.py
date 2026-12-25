"""Bounded, staged retrieval with revision and model scoped embeddings."""
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import re
from pathlib import Path
from time import monotonic
import unicodedata

from repository import CONFIG, Unavailable, canonical

DOMAIN_LIMIT = 4
SEMANTIC_ROUTE_LIMIT = 1200
TOPIC_LIMIT = 15
MAX_PAGE_ENTRIES = 180
DEFAULTS = {"lexical_min":.32,"semantic_min":.55,"semantic_weight":.60}


def grams(text):
    value=unicodedata.normalize("NFKC",text).casefold()
    words=set(re.findall(r"[a-z0-9][a-z0-9_-]*",value))
    for segment in re.findall(r"[\u3400-\u9fff]+",value):
        if len(segment)==1:
            words.add(segment)
        words.update(segment[i:i+2] for i in range(len(segment)-1))
    return words


def lex(query,text):
    target=grams(text)
    return len(query & target)/max(1,len(query))


def exact_codes(text):
    return set(re.findall(r"(?<![a-z0-9])[a-z][a-z0-9]*[-_][a-z0-9_-]*[0-9][a-z0-9_-]*(?![a-z0-9])",
                          unicodedata.normalize("NFKC",text).casefold()))


def relevance(tokens,codes,text):
    # An exact project identifier is a stronger locator than coverage of task instructions.
    return max(lex(tokens,text),.95 if codes & exact_codes(text) else 0)


def text_of(row):
    return "\n".join([row["title"],row["summary"],row["type"],*row["tags"],*row["use_when"]])


def select_domains(domains,question,explicit=""):
    if explicit:
        return [d for d in domains if d["id"]==explicit]
    tokens=grams(question)
    ranks=sorted(domains,key=lambda d:(-lex(tokens,d["description"]+" "+d["id"]),d["id"]!="general",d["id"]))
    # Keep routes bounded. Explicit domain filters let a reader resolve missed domains.
    return ranks[:DOMAIN_LIMIT]


def topic_key(topic,query):
    matched=lex(query," ".join([topic["label"],topic["id"],*topic.get("keywords",[])]))
    shard=int(topic["id"].rsplit("-",1)[-1])
    return (-matched,shard,topic["id"])


def index_pool(snap,question,domain,type_filter):
    from shared_memory import safe_reference,validate
    root=snap.document(CONFIG["index_root"],"index")
    domains=select_domains(root["domains"],question,domain)
    topics={}
    snap.prefetch(safe_reference(d["path"],"index/domains/") for d in domains)
    for d in domains:
        path=safe_reference(d["path"],"index/domains/")
        data=snap.document(path,"index")
        if data["kind"]!="domain" or data["id"]!=d["id"] or path!=f"index/domains/{d['id']}.json":
            raise ValueError("domain index pointer mismatch")
        for topic in data["topics"]:
            if not type_filter or re.search(r"-"+re.escape(type_filter)+r"-[0-9]+$",topic["id"]):
                topics[topic["id"]]=topic
    query=grams(question)
    selected=sorted(topics.values(),key=lambda t:topic_key(t,query))[:TOPIC_LIMIT]
    rows={}
    snap.prefetch(safe_reference(t["path"],"index/topics/") for t in selected)
    for topic in selected:
        path=safe_reference(topic["path"],"index/topics/")
        data=snap.document(path,"index")
        if data["kind"]!="topic" or data["id"]!=topic["id"] or path!=f"index/topics/{topic['id']}.json":
            raise ValueError("topic index pointer mismatch")
        if len(data["entries"])!=topic["count"]:
            raise ValueError("topic entry count mismatch")
        for row in data["entries"]:
            if row["path"]!=f"memory/{row['type']}/{row['id']}.json":
                raise ValueError("invalid card path in topic index")
            previous=rows.get(row["id"])
            if previous and previous!=row:
                raise ValueError("inconsistent cross-domain index record")
            rows[row["id"]]=row
    return (list(rows.values())[:MAX_PAGE_ENTRIES],
            len(domains)<len(root["domains"]) and not domain or len(selected)<len(topics))


class LocalEmbeddings:
    """User-supplied trusted local code; the default has no embedding provider."""
    def __init__(self, adapter):
        from runpy import run_path
        module = run_path(str(Path(adapter).resolve(strict=True)))
        self.model = module.get("MODEL_ID")
        self.call = module.get("embed")
        if not isinstance(self.model, str) or not self.model.strip() or not callable(self.call):
            raise ValueError("adapter must define MODEL_ID and embed(texts, query=False)")
        self.retry_after = 0

    def __call__(self,texts,query=False):
        if monotonic()<self.retry_after:
            raise OSError("local embedding service is cooling down")
        try:
            return self.call(texts,query=query)
        except OSError:
            self.retry_after=monotonic()+30
            raise


def vectors(cache,embed,rows):
    model=embed.model
    texts=[text_of(row) for row in rows]
    keys=[(model,r["id"],r["revision"],hashlib.sha256(t.encode()).hexdigest()) for r,t in zip(rows,texts)]
    result=[None]*len(rows)
    with cache.db() as db:
        for i,key in enumerate(keys):
            cached=db.execute("SELECT vec FROM embeddings WHERE model=? AND id=? AND rev=? AND digest=?",key).fetchone()
            if cached:
                result[i]=json.loads(cached[0])
    missing=[i for i,v in enumerate(result) if v is None]
    for n in range(0,len(missing),16):
        positions=missing[n:n+16]
        generated=embed([texts[i] for i in positions])
        if len(generated)!=len(positions):
            raise ValueError("embedding service returned incomplete vectors")
        with cache.db() as db:
            for i,vec in zip(positions,generated,strict=True):
                key=keys[i]
                db.execute("INSERT OR IGNORE INTO embeddings VALUES(?,?,?,?,?)",(*key,canonical(vec).decode()))
                result[i]=vec
    return result,len(rows)-len(missing)


def prune_vectors(cache,ident):
    with cache.db() as db:
        db.execute("DELETE FROM embeddings WHERE id=?",(ident,))


def is_current(row,at=None):
    if not row.get("valid_from") and not row.get("valid_until"):
        return row.get("status","active")=="active"
    at=at or datetime.now(timezone.utc)
    start,stop=row.get("valid_from"),row.get("valid_until")
    return (row.get("status","active")=="active"
            and (not start or datetime.fromisoformat(start)<=at)
            and (not stop or at<datetime.fromisoformat(stop)))


def estimated(value):
    return (len(canonical(value))+2)//3


class CatalogIndex:
    """Immutable posting lists for one verified catalog. Never store a user's query."""
    def __init__(self, manifest):
        from shared_memory import current_path
        if manifest["kind"]!="catalog":
            raise ValueError("wrong catalog kind")
        entries=manifest["entries"]
        self.by_id={row["id"]:row for row in entries}
        if len(self.by_id)!=len(entries):
            raise ValueError("duplicate memory ID in catalog")
        self.active=[]
        self.archived=[]
        self.terms=defaultdict(list)
        self.codes=defaultdict(list)
        for row in sorted(entries,key=current_path):
            if row["status"]=="active":
                self.active.append(row)
            elif row["status"]=="archived":
                self.archived.append(summary_row(row))
            else:
                continue
            text=text_of(row)
            for token in grams(text):
                self.terms[token].append(row["id"])
            for code in exact_codes(text):
                self.codes[code].append(row["id"])

    def scores(self, question):
        terms=grams(question)
        hits=Counter()
        for term in terms:
            hits.update(self.terms.get(term,()))
        scores={ident:count/len(terms) for ident,count in hits.items()}
        for code in exact_codes(question):
            for ident in self.codes.get(code,()):
                scores[ident]=max(scores.get(ident,0),.95)
        return scores


def catalog_index(snap):
    def build():
        manifest=snap.document("index/catalog.json","index")
        return CatalogIndex(manifest) if manifest is not None else None
    return snap.view.once("catalog",build)


def query_vector(service,snap,question):
    # Scoped task_context may ask for multiple types. Share the query only inside this request.
    key=(service.embed.model,question)
    if key not in snap.query_vectors:
        [vector]=service.embed([question],query=True)
        snap.query_vectors[key]=vector
    return snap.query_vectors[key]


def snapshot_vectors(service,snap,rows):
    """Reuse decoded vectors across routing, scoring and requests on this commit."""
    with snap.view.lock:
        model=service.embed.model
        if snap.view.compiled.get("model")!=model:
            snap.view.compiled.update(model=model,vectors={})
        table=snap.view.compiled["vectors"]
        keys=[(row["id"],row["revision"]) for row in rows]
        missing=[i for i,key in enumerate(keys) if key not in table]
        hits=len(rows)-len(missing)
        if missing:
            loaded,disk_hits=vectors(service.cache,service.embed,[rows[i] for i in missing])
            if service.embed.model!=model:
                raise ValueError("embedding model changed during retrieval")
            table.update((keys[i],vec) for i,vec in zip(missing,loaded,strict=True))
            hits+=disk_hits
        return [table[key] for key in keys],hits


def summary_row(row):
    from shared_memory import current_path
    keys=("id","type","title","summary","tags","use_when","priority","revision")
    result={**{k:row[k] for k in keys},"path":current_path(row)}
    if row["status"]=="archived":
        result["status"]="archived"
    else:
        result.update(valid_from=row["valid_from"],valid_until=row["valid_until"])
    return result


def global_route(service,snap,question,domain,type_filter,baseline,limited,*,scores=None):
    index=catalog_index(snap)
    if index is None:
        return baseline,limited,{"routing_total":len(baseline),"routing_mode":"legacy_shards"}
    now=datetime.now(timezone.utc)
    rows=[r for r in index.active if (not domain or domain in (r["domains"] or ["general"]))
          and (not type_filter or r["type"]==type_filter) and is_current(r,now)]
    seen=len(rows)
    if scores is None:
        scores=index.scores(question)
    def lexical(row):
        return scores.get(row["id"],0)
    semantic={}
    vector_hits=0
    if service.embed and limited and rows:
        try:
            query=query_vector(service,snap,question)
            route_rows=sorted(rows,key=lambda row:(-lexical(row),row["id"]))[:SEMANTIC_ROUTE_LIMIT]
            data,vector_hits=snapshot_vectors(service,snap,route_rows)
            semantic={row["id"]:sum(a*b for a,b in zip(query,vec,strict=True))
                      for row,vec in zip(route_rows,data,strict=True)}
        except (OSError,ValueError):
            semantic={}
    if seen>MAX_PAGE_ENTRIES:
        available={row["id"] for row in baseline}
        rows.sort(key=lambda row:(-max(lexical(row),semantic.get(row["id"],0)*.8),
                                  row["id"] not in available,row["id"]))
    selected=[summary_row(row) for row in rows[:MAX_PAGE_ENTRIES]]
    return selected,seen>MAX_PAGE_ENTRIES,{"routing_total":seen,
        "routing_mode":"global-hybrid" if semantic else "global-lexical",
        "routing_vectors_examined":len(semantic),"routing_vector_cache_hits":vector_hits}


def history_rows(service,snap,index,domain,type_filter,scores):
    if snap.freshness=="stale":
        raise Unavailable("history enumeration needs a fresh ref")
    if index is not None:
        rows=index.archived
        if domain or type_filter:
            rows=[row for row in rows if (not domain or domain in index.by_id[row["id"]]["domains"])
                  and (not type_filter or row["type"]==type_filter)]
        if len(rows)>MAX_PAGE_ENTRIES:
            rows=sorted(rows,key=lambda row:(-scores.get(row["id"],0),row["id"]))
            return rows[:MAX_PAGE_ENTRIES],True
        return rows,False
    from shared_memory import validate
    paths=service.remote.paths(snap.commit,"memory/")
    rows=[]
    for path in paths[:MAX_PAGE_ENTRIES]:
        card=validate("memory",snap.read(path))
        if (card["status"]=="archived" and (not domain or domain in card["domains"])
                and (not type_filter or card["type"]==type_filter)):
            rows.append(summary_row(card))
    return rows,len(paths)>MAX_PAGE_ENTRIES


def recall_batch(service,questions,type_filter="",domain="",top_k=3,token_budget=4000,
                 include_history=False,max_age_seconds=0,per_question_budget=550):
    """One snapshot, independent rankings, one response budget. Never persist query texts."""
    from shared_memory import TYPES, current_path
    if not isinstance(questions,list) or not 1<=len(questions)<=24 or any(
            not isinstance(q,str) or not q.strip() or len(q)>2000 for q in questions):
        raise ValueError("provide 1–24 nonempty questions of at most 2000 characters")
    if (not 1<=top_k<=12 or not 80<=token_budget<=8000 or not 16<=per_question_budget<=8000
            or type_filter and type_filter not in TYPES):
        raise ValueError("invalid batch filters, limit or budget")
    snap=service.fresh(offline=True,max_age_seconds=max_age_seconds)
    if include_history and snap.freshness=="stale":
        raise Unavailable("history enumeration needs a fresh ref")
    index=catalog_index(snap)
    if service.embed and monotonic()>=getattr(service.embed,"retry_after",0):
        unique=list(dict.fromkeys(questions))
        try:
            model=service.embed.model
            generated=service.embed(unique,query=True)
            if len(generated)==len(unique):
                snap.query_vectors.update(((model,q),vec) for q,vec in zip(unique,generated,strict=True))
        except (OSError,ValueError):
            pass  # Single-question retrieval will retry or report lexical mode.
    if index is not None and hasattr(snap.remote,"read_many"):
        # Coalesce likely permission checks. Semantic matches still go through recall.
        candidates={}
        threshold=CONFIG.get("ranking",DEFAULTS)["lexical_min"]
        for question in questions:
            scores=index.scores(question)
            for ident in sorted(scores,key=scores.get,reverse=True)[:top_k]:
                row=index.by_id[ident]
                if (scores[ident]>=threshold and (include_history or is_current(row))
                        and (not type_filter or row["type"]==type_filter)
                        and (not domain or domain in (row["domains"] or ["general"]))):
                    candidates[current_path(row)]=None
        if snap.freshness!="stale":
            snap.prefetch(candidates)
    result={"results":[],"next_index":0,"limited":True,**snap.metadata()}
    results_size=0
    for i,question in enumerate(questions):
        single=recall(service,question,type_filter,domain,top_k,per_question_budget,
                      include_history,snapshot=snap)
        row={key:single[key] for key in ("items","mode","routing_limited","truncated")}
        if "excluded" in single:
            row["excluded"]=single["excluded"]
        # Measure each row once, including commas and the exact envelope at this cursor.
        results_size+=len(canonical(row))+int(i>0)
        envelope={**result,"results":[],"next_index":i+1,"limited":i+1<len(questions)}
        if results_size+len(canonical(envelope))>token_budget*3:
            if not result["results"]:
                return {"status":"not_delivered","reason":"increase batch budget or reduce top_k"}
            break
        result["results"].append(row)
        result["next_index"]=i+1
        result["limited"]=envelope["limited"]
    return result


def recall(service,question,type_filter="",domain="",top_k=3,token_budget=550,
           include_history=False, *, snapshot=None,max_age_seconds=0):
    from method_approval import METHOD_TYPES, recall_allowed
    from shared_memory import TYPES
    if type_filter and type_filter not in TYPES:
        raise ValueError("unknown type filter")
    if not 1<=top_k<=12 or not 16<=token_budget<=8000:
        raise ValueError("top_k must be 1–12 and token_budget 16–8000")
    snap=snapshot or service.fresh(offline=True,max_age_seconds=max_age_seconds)
    index=catalog_index(snap) if question.strip() or include_history else None
    scores=index.scores(question) if index is not None else None
    rows,limited=[],False
    routing={"routing_total":0,"routing_mode":"shards"}
    if question.strip():
        # Shards are tie-breakers for overflow. They are also the fallback for pre-catalog refs.
        if index is None or len(index.active)>MAX_PAGE_ENTRIES:
            rows,limited=index_pool(snap,question,domain,type_filter)
        rows,limited,routing=global_route(service,snap,question,domain,type_filter,rows,limited,scores=scores)
        rows=[row for row in rows if is_current(row)]
    if include_history:
        archived,more=history_rows(service,snap,index,domain,type_filter,scores)
        rows.extend(archived)
        limited=limited or more
    settings=CONFIG.get("ranking",DEFAULTS)
    if scores is None:
        q=grams(question)
        codes=exact_codes(question)
        lexical=[relevance(q,codes,text_of(row)) for row in rows]
    else:
        lexical=[scores.get(row["id"],0) for row in rows]
    semantic=[None]*len(rows)
    mode="lexical"
    hits=0
    if service.embed and rows and monotonic()>=getattr(service.embed,"retry_after",0):
        try:
            vector=query_vector(service,snap,question)
            data,hits=snapshot_vectors(service,snap,rows)
            semantic=[round(sum(a*b for a,b in zip(vector,v,strict=True)),4) for v in data]
            mode="hybrid"
        except (OSError,ValueError):
            mode="lexical"
    ranks=[]
    for row,l,s in zip(rows,lexical,semantic):
        if l<settings["lexical_min"] and (s is None or s<settings["semantic_min"]):
            continue
        score=l if s is None else l*(1-settings["semantic_weight"])+s*settings["semantic_weight"]
        if row["priority"]=="high":
            score+=.03
        ranks.append((score,{**row,"match":{"lexical":round(l,4),"semantic":s},
                             "status":row.get("status","active")}))
    items=[]
    budget_cut=False
    excluded={}
    ranks.sort(key=lambda pair:(-pair[0],pair[1]["id"]))
    if ranks and hasattr(snap.remote,"read_many"):
        try:
            snap.prefetch(row["path"] for _,row in ranks[:max(8,top_k)])
        except Unavailable:
            pass  # A missing card is classified individually below.
    for _,row in ranks:
        if len(items)>=top_k:
            break
        if row["status"]=="archived" or row["type"] in (METHOD_TYPES | {"trait","identity","preference","cognition"}):
            # The index has no approval fields. Recheck the full card before releasing its summary.
            from task_compiler import applicable,confirmation_allows
            try:
                body=snap.document(row["path"],"memory")
            except Unavailable:
                excluded["body_unavailable"]=excluded.get("body_unavailable",0)+1
                continue
            if (not body or any(body[k]!=row[k] for k in
                                ("id","revision","type","status","title","summary","tags","use_when","priority")) or
                    not recall_allowed(body) or
                    not confirmation_allows(body) or
                    not (applicable(body) or include_history and body["status"]=="archived")):
                excluded["non_applicable"]=excluded.get("non_applicable",0)+1
                continue
        cost=len(canonical([*items,row]))
        if cost>token_budget*3:
            budget_cut=True
            continue
        items.append(deepcopy(row))
    return {"items":items,"mode":mode,"routing_limited":limited,"candidates_considered":len(rows),
            "vector_cache_hits":hits,"estimated_context_tokens":(len(canonical(items))+2)//3,
            "budget_method":"UTF-8 bytes / 3 rounded up; estimate for items only",**routing,
            "truncated":budget_cut or len(ranks)>top_k,**({"excluded":excluded} if excluded else {}),**snap.metadata()}
