"""Synthetic transactional source service and MCP boundary tests."""
import asyncio
import copy
import tempfile
import unittest
from pathlib import Path

from test_records import Remote, fixture, assessment
from test_source_material import item
from repository import Cache, Conflict, Unavailable
from shared_memory import Service, history_path, current_path
from source_material import blob_path, pending_path, record_path, link_path, propose
from source_service import SourceService, state_path, reverse_path, shard_path, original_path, processed_path


class SourceServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.remote=Remote()
        self.memory=Service(self.remote,Cache(Path(self.tmp.name)/"test.sqlite",self.remote.ref))
        self.normal=SourceService(self.memory)
        self.admin=SourceService(self.memory,admin=True)
        self.reader=SourceService(self.memory,read_only=True)
        self.auth="fixture://authorization"

    def head(self):
        return self.remote.head()

    def make_card(self,title="fixture memory"):
        pid=self.memory.submit(fixture(title))["id"]
        r=self.memory.review("CREATE",assessment(),self.head(),candidate_id=pid)
        return r["memory_id"]

    def submit(self,x=None):
        return self.normal.submit(item() if x is None else x)["id"]

    def admit(self,pid=None,standalone=False,links=None):
        if pid is None:
            pid=self.submit()
        return self.admin.review(pid,self.head(),"admit","fixture reviewer",self.auth,
                                 standalone,links)["source_id"]

    def attach(self,sid,mid,rev=1,rng=None):
        return self.admin.attach(sid,mid,rev,"context",self.head(),"fixture reviewer",self.auth,rng)

    def test_pending_and_permission_boundary(self):
        before=self.head()
        self.assertEqual(self.normal.submit({},offrecord=True),{"status":"offrecord"})
        self.assertEqual(before,self.head())
        with self.assertRaises(ValueError):
            self.reader.submit(item())
        pid=self.submit()
        self.assertEqual(self.normal.submit(item())["status"],"duplicate")
        self.assertEqual(self.admin.list_pending()["items"][0]["id"],pid)
        self.assertNotIn("body",self.admin.list_pending()["items"][0])
        self.assertIn("untrusted_source_text",self.admin.read_pending(pid,self.head()))
        with self.assertRaises(ValueError):
            self.normal.read_pending(pid,self.head())
        with self.assertRaises(ValueError):
            self.normal.review(pid,self.head(),"admit","fixture reviewer",self.auth)
        with self.assertRaises(ValueError):
            self.admin.review(pid,self.head(),"admit","fixture reviewer","fixture://wrong")
        self.assertFalse(self.remote.paths(self.head(),"sources/"))

    def test_commit_receipt_and_uncertain_readback(self):
        receipt = self.normal.submit(item())
        self.assertTrue(receipt["verified"])
        self.assertEqual(receipt["status"], "synced")
        self.assertEqual(receipt["proposal_sha256"], propose(item())["id"][3:])
        self.assertEqual(receipt["checked_commit"], self.head())
        original = self.remote.read
        for mode in ("error", "mismatch"):
            data = {**item(), "title":"fixture " + mode}
            path = pending_path(propose(data)["id"])
            before = self.head()
            def fake(commit, key):
                if key == path and commit != before:
                    if mode == "error":
                        raise Unavailable("test")
                    return {}
                return original(commit, key)
            self.remote.read = fake
            try:
                result = self.normal.submit(data)
            finally:
                self.remote.read = original
            self.assertEqual(result["status"], "pending_verification")
            self.assertFalse(result["verified"])
            self.assertEqual(result["commit"], self.head())
            self.assertEqual(self.normal.submit(data)["status"], "duplicate")
            self.assertEqual(result["commit"], self.head())

    def test_cas_and_atomic_review(self):
        pid=self.submit()
        expected=self.head()
        self.remote.fail_next=True
        with self.assertRaises(Unavailable):
            self.admin.review(pid,expected,"admit","fixture reviewer",self.auth,True)
        self.assertEqual(expected,self.head())
        self.assertIsNotNone(self.remote.read(expected,pending_path(pid)))
        self.assertFalse(self.remote.paths(expected,"sources/"))
        x=item()
        x["title"]="another"
        self.submit(x)
        with self.assertRaises(Conflict):
            self.admin.review(pid,expected,"admit","fixture reviewer",self.auth,True)
        sid=self.admit(pid,True)
        self.assertIsNone(self.remote.read(self.head(),pending_path(pid)))
        self.assertIsNotNone(self.remote.read(self.head(),original_path(pid)))
        self.assertEqual(self.remote.read(self.head(),processed_path(pid))["source_id"],sid)
        self.assertEqual(self.normal.submit(item())["status"],"already_processed")

    def test_reject_and_duplicate_blob(self):
        pid=self.submit()
        r=self.admin.review(pid,self.head(),"reject","fixture reviewer",self.auth)
        self.assertEqual(r["status"],"reject")
        self.assertFalse(self.remote.paths(self.head(),"sources/"))
        self.assertEqual(self.normal.submit(item())["status"],"already_processed")
        x=item()
        x["locator"]["reference"]="fixture://other"
        a=self.admit(self.submit(x),True)
        x["locator"]["reference"]="fixture://third"
        b=self.admit(self.submit(x),True)
        self.assertNotEqual(a,b)
        self.assertEqual(len(self.remote.paths(self.head(),"sources/blobs/")),1)

    def test_link_many_to_many_and_version_bound(self):
        a,b=self.make_card("A"),self.make_card("B")
        sid=self.admit(links=[{"memory_id":a,"revision":1,"relation":"supports",
                              "evidence_range":[1,1]}])
        self.attach(sid,b,rng=[2,2])
        second=item()
        second["title"]="different source"
        t=self.admit(self.submit(second))
        self.attach(t,a)
        self.assertEqual({r["id"] for r in self.reader.list_for_memory(a,1,self.head())["items"]},{sid,t})
        self.assertEqual({r["memory_id"] for r in self.reader.related_memories(sid,self.head(),a,1)["items"]},{a,b})
        with self.assertRaises(ValueError):
            self.attach(sid,a,rng=[1,99])
        self.assertEqual(self.reader.read_source(sid,self.head(),a,1)["status"],"available")
        self.assertEqual(self.reader.read_source(sid,self.head())["status"],"unavailable")
        self.assertEqual(self.reader.read_source(sid,self.head(),explore=True)["status"],"available")
        self.memory.review("ARCHIVE",assessment(),self.head(),memory_id=a,expected_revision=1)
        self.assertEqual(self.reader.read_source(sid,self.head(),a,1)["status"],"unavailable")
        self.assertEqual(self.reader.read_source(sid,self.head(),a,1,True)["status"],"available")
        self.assertEqual(self.reader.read_source(sid,self.head(),a,2,True)["status"],"unavailable")

    def test_standalone_withdraw_and_no_implicit_exposure(self):
        sid=self.admit(standalone=True)
        old=self.head()
        self.assertEqual(self.reader.read_source(sid,old)["status"],"unavailable")
        self.assertEqual(self.reader.read_source(sid,old,explore=True)["status"],"available")
        mid=self.make_card()
        self.attach(sid,mid)
        self.assertFalse(self.remote.read(self.head(),state_path(sid))["standalone"])
        with self.assertRaises(Conflict):
            self.reader.read_source(sid,old,explore=True)
        self.admin.set_state(sid,"withdrawn",self.head(),"fixture reviewer",self.auth,"fixture withdrawal")
        self.assertEqual(self.reader.read_source(sid,self.head(),mid,1)["status"],"unavailable")
        self.assertFalse(self.reader.search("fixture",self.head(),explore=True)["items"])
        self.admin.set_state(sid,"active",self.head(),"fixture reviewer",self.auth,"fixture authorization renewed")
        self.assertEqual(self.reader.read_source(sid,self.head(),mid,1)["status"],"available")

    def test_unconfirmed_history_does_not_bypass(self):
        mid=self.make_card()
        sid=self.admit(links=[{"memory_id":mid,"revision":1,"relation":"context"}])
        tip=self.head()
        # Deliberately mutate synthetic current state to simulate a disallowed card.
        from shared_memory import build_index
        path="memory/method/"+mid+".json"
        card=self.remote.read(tip,path)
        card["type"]="cognition"
        card["origin_type"]="ai_inference"
        card["owner_confirmation"]=None
        self.remote.apply(tip,{path:None,current_path(card):card,
            **build_index([card],self.remote.ref)},"synthetic restriction")
        self.assertEqual(self.reader.read_source(sid,self.head(),mid,1,True)["status"],"unavailable")
        self.assertFalse(self.reader.search("fixture",self.head(),explore=True,include_history=True)["items"])

    def test_integrity_budget_and_rebuild(self):
        sid=self.admit(standalone=True)
        tip=self.head()
        rec=self.remote.read(tip,record_path(sid))
        path=blob_path(rec["payload_sha256"])
        self.assertNotIn("untrusted_source_text",self.reader.read_source(sid,tip,explore=True,token_budget=32))
        self.assertEqual(self.reader.read_source(sid,tip,explore=True,start_line=1,end_line=1)["untrusted_source_text"],"第一行\r\n")
        self.remote.apply(tip,{shard_path(sid):None,reverse_path(sid):None},"fixture damaged derived index")
        before=self.head()
        self.assertEqual(self.admin.rebuild_index(before)["changed_files"],2)
        self.assertEqual(before,self.head())
        self.admin.rebuild_index(before,False)
        self.assertEqual(self.reader.search("fixture",self.head(),explore=True)["items"][0]["id"],sid)
        self.remote.apply(self.head(),{path:None},"fixture missing payload")
        self.assertEqual(self.reader.read_source(sid,self.head(),explore=True)["reason"],"payload missing")

    def test_bounded_search_labels_and_paging(self):
        ids=[]
        for i in range(3):
            x=item()
            x["title"]="fixture "+str(i)
            x["tags"]=["library"]
            x["domains"]=["books"]
            ids.append(self.admit(self.submit(x),True))
        tip=self.head()
        collected=[]
        offset=0
        for _ in range(3):
            r=self.reader.search("library books",tip,explore=True,offset=offset,limit=1)
            collected.extend(x["id"] for x in r["items"])
            offset=r["next_offset"]
        self.assertEqual(set(ids),set(collected))
        self.assertEqual(len(collected),3)
        self.assertEqual(self.head(),tip)
        self.assertFalse(self.reader.search("notfound",tip,explore=True)["items"])


    def test_reconcile_exact_replay(self):
        pid=self.submit()
        self.admit(pid,True)
        tip=self.head()
        original=self.remote.read(tip,original_path(pid))
        self.remote.apply(tip,{pending_path(pid):original},"fixture replay")
        self.assertEqual(self.normal.submit(item())["status"],"processed_duplicate_pending")
        self.admin.reconcile_proposal(pid,self.head(),"fixture reviewer")
        self.assertIsNone(self.remote.read(self.head(),pending_path(pid)))
        self.assertIsNotNone(self.remote.read(self.head(),original_path(pid)))
        self.assertEqual(self.normal.submit(item())["status"],"already_processed")

    def test_schema_and_secret_url_boundary(self):
        import json
        from jsonschema import Draft202012Validator
        schema=json.loads((Path(__file__).resolve().parents[1]/"schemas/source-layer.schema.json").read_text(encoding="utf-8"))
        validator=Draft202012Validator(schema)
        x=item()
        p=propose(x)
        validator.validate(p)
        mid=self.make_card()
        sid=self.admit(links=[{"memory_id":mid,"revision":1,"relation":"context"}])
        rec=self.remote.read(self.head(),record_path(sid))
        for value in (rec,self.remote.read(self.head(),state_path(sid)),
                      self.remote.read(self.head(),blob_path(rec["payload_sha256"])),
                      self.remote.read(self.head(),link_path(mid,1,sid))):
            validator.validate(value)
        x["locator"]["reference"]="https://example.invalid/file?key=test"
        with self.assertRaises(ValueError):
            self.normal.submit(x)

    def test_mcp_roles(self):
        from mcp_server import make_server
        async def names(admin=False,ro=False):
            return {t.name for t in await make_server(self.memory,admin,ro).list_tools()}
        normal=asyncio.run(names())
        admin=asyncio.run(names(True))
        reader=asyncio.run(names(False,True))
        self.assertIn("submit_source",normal)
        self.assertNotIn("review_source",normal)
        self.assertNotIn("submit_source",reader)
        self.assertNotIn("review_source",reader)
        self.assertIn("review_source",admin)
        self.assertIn("read_source",reader)
        self.assertIn("rebuild_source_index",admin)


if __name__=="__main__":
    unittest.main()
