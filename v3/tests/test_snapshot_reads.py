"""Regression checks for the local read model and immutable Git transport."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from repository import Cache, Conflict, GitHub, PrivateRepositoryRequired, Unavailable, canonical
from retrieval import LocalEmbeddings, estimated, recall_batch
from shared_memory import Service, build_index, current_path
from source_service import SourceService
from test_records import Remote
from fixtures import card, StubEmbeddings
from test_source_material import item


class BatchRemote(Remote):
    def __init__(self):
        super().__init__()
        self.reads = []
        self.checks = 0

    def head(self):
        self.checks += 1
        return super().head()

    def read_many(self, commit, paths):
        self.reads.append(list(paths))
        return {p: self.read(commit, p) for p in paths}


class ReadModelTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.remote = BatchRemote()
        cache = Cache(Path(temporary.name) / "local.sqlite", self.remote.ref)
        self.service = Service(self.remote, cache)
        self.cards = [card(i, f"project-{i}", f"topic {i}", "projects",
                           "archived" if i>=10 else "active") for i in range(100)]
        self.remote.data[self.remote.tip].update(build_index(self.cards, self.remote.ref))
        self.remote.data[self.remote.tip].update({current_path(c):c for c in self.cards})

    def test_no_history_scan_and_immutable_results(self):
        answer = self.service.recall("project-37", include_history=True)
        self.assertEqual(answer["items"][0]["id"], self.cards[37]["id"])
        self.assertLessEqual(sum(len(group) for group in self.remote.reads), 10)
        answer["items"][0]["tags"].append("caller mutation")
        repeated = self.service.recall("project-37", include_history=True)
        self.assertNotIn("caller mutation", repeated["items"][0]["tags"])
        current = self.service.read_memory(self.cards[1]["id"])["memory"]
        current["content"].clear()
        self.assertTrue(self.service.read_memory(self.cards[1]["id"])["memory"]["content"])
        self.assertFalse(self.service.recall("project-37")["items"])

    def test_atomic_generation_change_and_old_reader(self):
        old = self.service.fresh()
        c = self.cards[0]
        old.document(current_path(c), "memory")
        revised = {**c, "summary":"updated", "revision":2}
        self.remote.apply(old.commit, {current_path(c):revised,
                          **build_index([revised,*self.cards[1:]], self.remote.ref)}, "revision")
        self.assertEqual(self.service.read_memory(c["id"])["memory"]["revision"], 2)
        self.assertEqual(self.service.read_memory(c["id"],snapshot=old)["memory"]["revision"], 1)
        with self.assertRaises(Conflict):
            self.service.read_memory(c["id"],expected_commit=old.commit,max_age_seconds=60)

    def test_parallel_first_read_compiles_one_generation(self):
        with ThreadPoolExecutor(4) as executor:
            answers = list(executor.map(self.service.recall, ["project-5"]*8))
        self.assertTrue(all(a["items"] == answers[0]["items"] for a in answers))
        paths = [p for batch in self.remote.reads for p in batch]
        self.assertEqual(paths.count("index/catalog.json"), 1)
        self.assertEqual(paths.count(current_path(self.cards[5])), 1)

    def test_batch_parity_budget_and_input(self):
        queries = ["project-2","project-25","unrelated","project-99"]
        result = recall_batch(self.service, queries, include_history=True)
        self.assertEqual(self.remote.checks, 1)
        self.assertFalse(result["limited"])
        for question,answer in zip(queries, result["results"], strict=True):
            expected = self.service.recall(question, include_history=True)
            self.assertEqual(answer["items"], expected["items"])
        page = recall_batch(self.service, queries*5, include_history=True, token_budget=550)
        self.assertLessEqual(estimated(page), 550)
        self.assertTrue(page["limited"])
        self.assertEqual(page["next_index"], len(page["results"]))
        self.assertGreater(page["next_index"], 0)
        for bad in ([], ["x"]*25, [" "], ["x", None]):
            with self.assertRaises(ValueError):
                recall_batch(self.service,bad)

    def test_history_can_rank_an_exact_match_beyond_first_page(self):
        tail = [card(i, f"project-{i}", "old project", "projects", "archived")
                for i in range(100, 250)]
        self.remote.apply(self.remote.tip,{**build_index(self.cards+tail,self.remote.ref),
                          **{current_path(c):c for c in tail}}, "extend history")
        result=self.service.recall("project-247", include_history=True)
        self.assertEqual(result["items"][0]["title"],"project-247")
        self.assertTrue(result["routing_limited"])
        self.assertFalse(self.service.recall("project-247")["items"])

    def test_batch_embeds_distinct_questions_once(self):
        class Counted(StubEmbeddings):
            def __init__(self):
                super().__init__()
                self.queries=[]

            def __call__(self,texts,query=False):
                if query:
                    self.queries.append(list(texts))
                return super().__call__(texts,query=query)

        self.service.embed=Counted()
        result=recall_batch(self.service,["project-2","project-3","project-2"])
        self.assertEqual(self.service.embed.queries,[["project-2","project-3"]])
        self.assertEqual(result["results"][0],result["results"][2])
        self.assertEqual(result["results"][0]["mode"],"hybrid")

    def test_task_coalesces_head_and_query_vector(self):
        embed = StubEmbeddings()
        self.service.embed = Mock(wraps=embed, model=embed.model, retry_after=0)
        self.service.task_context("project-2",["method","project","preference"])
        self.assertEqual(self.remote.checks, 1)
        self.assertEqual(sum(bool(c.kwargs.get("query")) for c in self.service.embed.call_args_list), 1)

    def test_window_never_applies_to_administrative_reads_or_expected_commit(self):
        first=self.service.recall("project-0")
        self.remote.recent_head=Mock(return_value=(first["commit"],first["checked_at"]))
        self.remote.apply(self.remote.tip,{},"new HEAD")
        cached=self.service.recall("project-0",max_age_seconds=30)
        self.assertEqual(cached["freshness"],"snapshot")
        self.assertEqual(cached["commit"],first["commit"])
        self.assertEqual(self.remote.checks,1)
        self.assertEqual(self.service.list_candidates()["commit"],self.remote.tip)
        with self.assertRaises(Conflict):
            self.service.read_memory(self.cards[0]["id"],expected_commit=first["commit"],max_age_seconds=30)
        with self.assertRaises(ValueError):
            self.service.recall("project-0",max_age_seconds=61)

    def test_warm_permission_checks_and_legacy_fallback(self):
        row=self.cards[2]
        path=current_path(row)
        self.assertTrue(self.service.recall("project-2")["items"])
        changed={**row,"origin_type":"observed",
                 "sources":[{**row["sources"][0],"origin_type":"observed"}]}
        self.remote.apply(self.remote.tip,{path:changed},"approval now required")
        self.assertFalse(self.service.recall("project-2")["items"])
        self.remote.apply(self.remote.tip,{"index/catalog.json":None},"legacy")
        old=self.service.recall("project-1")
        self.assertEqual(old["routing_mode"],"legacy_shards")
        self.assertTrue(old["items"])
        self.assertTrue(self.service.recall("project-25",include_history=True)["items"])

    def test_source_search_routing_and_withdrawal(self):
        admin = SourceService(self.service,admin=True)
        reader = SourceService(self.service,read_only=True)
        ident = admin.submit(item())["id"]
        sid = admin.review(ident,self.remote.tip,"admit","test","fixture://authorization",True)["source_id"]
        initial = self.remote.tip
        result = reader.search_batch(["topic","absent","fixture"],initial,explore=True)
        self.assertEqual(result["items"][0]["query_indices"],[0,2])
        self.assertNotIn("body",result["items"][0])
        self.assertEqual(admin.rebuild_index(initial,simulate=True)["changed_files"],0)
        with self.service.cache.db() as db:
            self.assertFalse(db.execute("SELECT path FROM blobs WHERE path LIKE 'sources/%'").fetchall())
        admin.set_state(sid,"withdrawn",initial,"test","fixture://authorization","withdraw")
        with self.assertRaises(Conflict):
            reader.search("topic",initial,explore=True)
        self.assertFalse(reader.search("topic",self.remote.tip,explore=True)["items"])

    def test_embedding_failure_is_bounded_and_recovers(self):
        embed = LocalEmbeddings.__new__(LocalEmbeddings)
        embed.retry_after = 0
        embed.call = Mock(side_effect=[OSError("offline"), [[1.0]]])
        with patch("retrieval.monotonic",return_value=10):
            for _ in range(2):
                with self.assertRaises(OSError):
                    embed(["question"],query=True)
        self.assertEqual(embed.call.call_count,1)
        with patch("retrieval.monotonic",return_value=41):
            self.assertEqual(embed(["question"],query=True),[[1.0]])


class GitTransportTests(unittest.TestCase):
    def setUp(self):
        self.commit = "a"*40
        target = patch("repository.REPO", "example-test/fixture")
        target.start()
        self.addCleanup(target.stop)
        self.repo = {"isPrivate":True,"visibility":"PRIVATE","nameWithOwner":"example-test/fixture","ref":{"target":{"oid":self.commit}}}
        self.request = Mock(return_value={"data":{"repository":self.repo}})
        self.remote = GitHub(request=self.request)

    def test_bounded_head_and_privacy_revocation(self):
        with patch("repository.monotonic",return_value=10):
            self.assertEqual(self.remote.head(),self.commit)
        with patch("repository.monotonic",return_value=19):
            self.assertEqual(self.remote.recent_head(10)[0],self.commit)
        with patch("repository.monotonic",return_value=20):
            self.assertIsNone(self.remote.recent_head(10))
        self.repo["isPrivate"] = False
        with self.assertRaises(PrivateRepositoryRequired):
            self.remote.head()
        self.assertIsNone(self.remote.recent_head(60))

    def test_batch_hash_private_name_and_partial_response(self):
        raw = canonical({"value":"中文"})
        oid = hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()
        blob = {"oid":oid,"isTruncated":False,"byteSize":len(raw),"text":raw.decode()}
        self.repo["b0"] = blob
        path = "index/catalog.json"
        self.assertEqual(self.remote.read_many(self.commit,[path])[path]["value"],"中文")
        with self.assertRaises(Unavailable):
            self.remote.read_many(self.commit,[path,"index/root.json"])
        blob["text"] = raw.decode().replace("中文","篡改")
        with self.assertRaises(Unavailable):
            self.remote.read_many(self.commit,[path])
        self.repo["nameWithOwner"]="other/repo"
        with self.assertRaises(PrivateRepositoryRequired):
            self.remote.read_many(self.commit,[path])
        with self.assertRaises(ValueError):
            self.remote.read_many(self.commit,["../invalid.json"])

    def test_tree_reuses_only_identical_blob_hashes(self):
        path="index/root.json"
        raw=canonical({"checked":True})
        oid=hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()
        self.repo["b0"]={"oid":oid,"isTruncated":False,"byteSize":len(raw),"text":raw.decode()}
        result=self.remote.read_many(self.commit,[path])
        other="b"*40
        self.request.return_value={"sha":other,"truncated":False,
                                   "tree":[{"path":path,"type":"blob","sha":oid}]}
        self.remote.paths(other,"index/")
        self.assertEqual(self.remote.read_many(other,[path]),result)
        self.assertEqual(self.request.call_count,2)
        self.request.return_value={"sha":"c"*40,"truncated":True,"tree":[]}
        with self.assertRaises(Unavailable):
            self.remote.paths("c"*40,"index/")

    def test_pin_only_accepts_identical_runtime_trees_when_requested(self):
        from repository import CONFIG
        config = {**CONFIG, "repository": self.remote.repo}
        self.remote.private=Mock()
        self.remote.read=Mock(return_value=config)
        self.remote.request=Mock(return_value={"object":{"sha":self.commit}})
        raw=canonical(config)
        oid=hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()
        objects={f"{k}{i}":{"oid":"1"*40} for k in ("old","new") for i in range(3)}
        objects.update(ref={"target":{"oid":self.commit}},
                       config={"oid":oid,"isTruncated":False,"byteSize":len(raw),"text":raw.decode()})
        self.remote._query=Mock(return_value=objects)
        old="b"*40
        with self.assertRaises(Unavailable):
            self.remote.verify_entrypoint(old)
        self.assertEqual(self.remote.verify_entrypoint(old,allow_workspace_updates=True), self.commit)
        self.remote._query.return_value["new0"]={"oid":"2"*40}
        with self.assertRaises(Unavailable):
            self.remote.verify_entrypoint(old,allow_workspace_updates=True)
