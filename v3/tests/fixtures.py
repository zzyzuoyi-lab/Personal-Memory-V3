"""Fictional inputs generated for offline tests only."""
from repository import stamp
from test_records import fixture, assessment


def agent(name="fixture"):
    return {"agent_id":name,"client":name,"model":None,"identity_basis":"self_reported","generated_at":stamp()}


def contextual(name="fixture",scope="测试书架",**changes):
    row=fixture("图书馆书签排序",applicability=scope,**changes)
    row["agent"]=name
    row["producer"]=agent(name)
    row["context"]={"background":"虚构图书馆开馆测试","trigger":"书签顺序校验",
        "reasoning":"unknown","temporal_context":{"state":"current","stage":"test","observed_at":None},
        "source_refs":[row["source"]["locator"]],"claim_kind":(
            "external_knowledge" if row["origin_type"]=="objective" else "decision")}
    return row


def finding(kind="independent"):
    return {"finding":kind,"reason":"Fixture scope checked"}


def card(i,title,summary,domain,status="active"):
    item=fixture(title,summary=summary,tags=[title[:12]],domains=[domain],use_when=[summary],
                 content={"claim":summary})
    fields={k:item[k] for k in ("type","origin_type","title","summary","tags","domains","use_when",
                                  "content","applicability","uncertainty","stance","evidence_state","related")}
    return {**fields,"schema_version":"3.1","id":f"m-{i:024x}","revision":1,"status":status,
            "created_at":"2000-01-01T00:00:00Z","updated_at":"2000-01-01T00:00:00Z",
            "sources":[item["source"]],"assessment":assessment(),"owner_confirmation":None,
            "priority":"normal","validity":""}


class StubEmbeddings:
    model="synthetic-deterministic-v1"
    def __init__(self):
        self.docs=0
    def __call__(self,texts,query=False):
        if not query:
            self.docs+=len(texts)
        return [[1,0] for _ in texts]
