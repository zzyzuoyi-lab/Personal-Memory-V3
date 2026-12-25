"""No network. All repositories, users and records are synthetic."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import asyncio
from unittest import TestCase
from unittest.mock import Mock, patch

import init_data
import repository
from fixtures import agent, contextual, finding
from mcp_server import make_server
from repository import Cache, Conflict, GitHub, PrivateRepositoryRequired, Unavailable
from shared_memory import Service
from test_records import Remote, assessment

TARGET = "example-test/fixture"
PIN = "a"*40


class TargetTests(TestCase):
    def test_invalid_target_never_connects(self):
        request = Mock()
        for repo in [repository.PLACEHOLDER, "", "name/..", "user/repo?query",
                     "owner/repo/extra", "user/target\n", 'owner/target"']:
            with self.subTest(repo=repo), patch("repository.REPO", repo):
                with self.assertRaises(PrivateRepositoryRequired):
                    GitHub(request=request)
        request.assert_not_called()

    @patch("repository.REPO", TARGET)
    def test_no_mismatched_public_or_internal_store(self):
        for private, visibility, name in [(False, "public", TARGET), (True, "internal", TARGET),
                                           (True, "private", "other/fixture"), (True, None, TARGET)]:
            request = Mock(return_value={"private":private,"full_name":name,"visibility":visibility})
            with self.assertRaises(PrivateRepositoryRequired):
                GitHub(request=request).apply(PIN, {}, "fixture")
            request.assert_called_once_with("repos/" + TARGET)
        for ref in ["main", "other", "../memory-data"]:
            with self.assertRaises(ValueError):
                GitHub(ref, request=Mock())

    @patch("repository.REPO", TARGET)
    def test_graphql_visibility(self):
        for level in ["PUBLIC", "INTERNAL", None]:
            request = Mock(return_value={"data":{"repository":{
                "nameWithOwner":TARGET,"isPrivate":True,"visibility":level,
                "ref":{"target":{"oid":PIN}}}}})
            with self.assertRaises(PrivateRepositoryRequired):
                GitHub(request=request).head()

    def test_preview_is_empty_and_offline(self):
        with patch("init_data.GitHub") as factory:
            data = init_data.plan()
            self.assertEqual(set(data), {"index/root.json", "index/catalog.json"})
            self.assertEqual(data["index/root.json"]["domains"], [])
            self.assertEqual(data["index/catalog.json"]["entries"], [])
            for repo, sha in [("wrong", PIN),(init_data.REPO, "short")]:
                with self.assertRaises(ValueError):
                    init_data.initialize(repo, sha)
            factory.assert_not_called()

    @patch("init_data.REPO", TARGET)
    @patch("init_data.GitHub")
    def test_refuse_existing_branch(self, factory):
        remote = factory.return_value
        remote.ref = "memory-data"
        remote.request.return_value = {"object":{"sha":PIN}}
        with self.assertRaises(Conflict):
            init_data.initialize(TARGET, PIN)
        remote.verify_entrypoint.assert_called_once_with(PIN)
        self.assertEqual(remote.request.call_count, 1)

    @patch("init_data.REPO", TARGET)
    @patch("init_data.GitHub")
    def test_orphan_creation_and_readback(self, factory):
        remote = factory.return_value
        remote.base = "repos/" + TARGET
        remote.ref = "memory-data"
        commit = "b"*40
        remote.request.side_effect = [None, {"sha":"c"*40}, {"sha":commit}, {}]
        remote.head.return_value = commit
        remote.read.side_effect = lambda sha, path: init_data.plan()[path] if sha == commit else None
        self.assertTrue(init_data.initialize(TARGET, PIN)["verified"])
        calls = remote.request.call_args_list
        tree = calls[1].args[1]["tree"]
        self.assertEqual({i["path"]:json.loads(i["content"]) for i in tree}, init_data.plan())
        self.assertEqual(calls[2].args[1]["parents"], [])
        self.assertEqual(calls[3].args[1], {"ref":"refs/heads/memory-data","sha":commit})
        self.assertEqual(remote.read.call_count, 2)
        self.assertEqual(remote.verify_owned.call_count, 5)
        remote.verify_owned.assert_called_with(remote.verify_owned.return_value)

    @patch("init_data.REPO", TARGET)
    @patch("init_data.GitHub")
    def test_unverified_creation_is_not_success(self, factory):
        remote = factory.return_value
        remote.base = "repos/" + TARGET
        remote.ref = "memory-data"
        remote.request.side_effect = [None, {"sha":"b"*40}, {"sha":PIN}, {}]
        remote.head.return_value = PIN
        remote.read.return_value = {}
        with self.assertRaises(Unavailable):
            init_data.initialize(TARGET, PIN)


async def invoke(server, name, **args):
    result = await server.call_tool(name, args)
    if isinstance(result, tuple):
        return result[1]
    if isinstance(result, dict):
        return result
    return json.loads(result[0].text)


class IntegrationTests(TestCase):
    def test_role_boundaries_and_retrieval(self):
        asyncio.run(self.exercise())

    async def exercise(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        remote = Remote()
        service = Service(remote, Cache(Path(temp.name) / "test.sqlite", remote.ref))
        reader = make_server(service, read_only=True)
        normal = make_server(service)
        admin = make_server(service, admin=True)
        read_tools = {t.name for t in await reader.list_tools()}
        normal_tools = {t.name for t in await normal.list_tools()}
        admin_tools = {t.name for t in await admin.list_tools()}
        self.assertEqual(normal_tools-read_tools, {"feedback","submit_candidate","submit_source","sync_pending"})
        self.assertTrue({"review","review_source","rebuild_catalog"} <= admin_tools-normal_tools)
        self.assertNotIn("read_legacy_evidence", admin_tools)
        query = "图书馆书签排序"
        self.assertFalse((await invoke(reader, "recall", question=query))["items"])
        pending = await invoke(normal,"submit_candidate",item=contextual(type="knowledge"))
        self.assertEqual(pending["status"],"synced")
        self.assertFalse((await invoke(reader, "recall", question=query))["items"])
        queue = await invoke(admin,"list_candidates")
        outcome = await invoke(admin,"review",action="CREATE",assessment=assessment(),
                               candidate_id=pending["id"],expected_commit=queue["commit"],
                               review_context=finding(),reviewer=agent("fixture-reviewer"))
        self.assertEqual(outcome["status"],"synced")
        found = await invoke(reader,"recall",question=query)
        self.assertEqual(found["freshness"],"fresh")
        row = found["items"][0]
        card = await invoke(reader,"read_memory",memory_id=row["id"],path=row["path"],
                            expected_commit=found["commit"],expected_revision=row["revision"])
        self.assertEqual(card["memory"]["title"],query)
        routes = await invoke(reader,"locate_project",entity=query)
        self.assertEqual(routes["active"][0]["id"],row["id"])
        context = await invoke(reader,"task_context",question=query,needed_types=["knowledge"],
                               scenario="general",entity=query,token_budget=2800)
        self.assertEqual(context["memories"][0]["id"], row["id"])
        # The same record can be reached directly from the root in one snapshot.
        files = remote.data[found["commit"]]
        domain = files[files["index/root.json"]["domains"][0]["path"]]
        topic = files[domain["topics"][0]["path"]]
        pointer = topic["entries"][0]
        self.assertEqual(files[pointer["path"]]["id"],row["id"])
        self.assertEqual(files[pointer["path"]]["revision"],row["revision"])
