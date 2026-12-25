"""New-install acceptance with a real local Git remote and an in-memory GitHub API."""
import base64
from copy import deepcopy
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import install
import init_data
import repository
from repository import Account, Conflict, GitHub, OwnedStore, PrivateRepositoryRequired, Unavailable


LOGIN = "fixture-user"
USER = {"login": LOGIN, "type": "User", "id": 71}
NAME = "personal-memory-store"
TARGET = f"{LOGIN}/{NAME}"
PRIVATE = {"full_name": TARGET, "owner": USER, "id": 91, "fork": False,
           "private": True, "visibility": "private"}
LOCAL_GIT = install.git


class FixtureHub:
    def __init__(self, tmp):
        self.remote = tmp / "empty.git"
        self.user = USER.copy()
        self.repo = None
        self.taken = set()
        self.branches = []
        self.writes = []
        self.code = self.data = None
        self.indexes = {}
        self.env = {k:v for k,v in os.environ.items() if not k.upper().startswith("GIT_")}
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0")

    def git(self, store, *args):
        if args[0] != "push":
            return LOCAL_GIT(store, *args)
        assert self.repo and self.repo["private"] is True and self.user == USER
        assert args[1] == "https://github.com/" + self.repo["full_name"] + ".git"
        assert len(args) == 3 and args[2].endswith(":refs/heads/main")
        self.writes.append("push")
        subprocess.run(["git", "init", "--bare", "--template=", str(self.remote)],
                       capture_output=True, env=self.env, check=True)
        subprocess.run(["git", "push", str(self.remote), args[2]], cwd=store, env=self.env,
                       capture_output=True, check=True)
        self.code = LOCAL_GIT(self.remote, "rev-parse", "refs/heads/main")

    def api(self, path, payload=None, missing=False):
        if path == "user":
            return self.user.copy()
        if path == "user/repos":
            assert payload["private"] is True and payload["auto_init"] is False
            self.writes.append(path)
            self.repo = {**deepcopy(PRIVATE), "full_name": LOGIN+"/"+payload["name"]}
            return deepcopy(self.repo)
        if self.repo is None:
            assert missing and path.startswith("repos/") and payload is None
            return {"id":20} if path[6:] in self.taken else None
        if path == "graphql":
            assert payload["query"].startswith("query ") and "memory-data" in payload["query"]
            return {"data":{"repository":{"nameWithOwner":self.repo["full_name"], "isPrivate":True,
                    "visibility":"PRIVATE","ref":{"target":{"oid":self.data}}}}}
        prefix = "repos/" + self.repo["full_name"]
        assert path.startswith(prefix)
        key = path[len(prefix):]
        if not key:
            return deepcopy(self.repo)
        if key == "/branches":
            return self.branches
        if key == "/git/ref/heads/main":
            return {"object":{"sha":self.code}}
        if key == "/git/ref/heads/memory-data":
            return {"object":{"sha":self.data}} if self.data else None
        if key.startswith("/contents/"):
            name, sha = key[10:].split("?ref=")
            if name == "v3/config.json":
                assert self.code == sha
                raw = subprocess.check_output(["git", "show", sha+":"+name], cwd=self.remote, env=self.env)
            else:
                assert self.data == sha
                raw = self.indexes[name]
            oid = hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()
            return {"type":"file", "encoding":"base64", "content":base64.b64encode(raw).decode(), "sha":oid}
        self.writes.append(key)
        if key == "/git/trees":
            self.indexes = {i["path"]:i["content"].encode() for i in payload["tree"]}
            return {"sha":"d"*40}
        if key == "/git/commits":
            assert payload["parents"] == [] and payload["tree"] == "d"*40
            return {"sha":"b"*40}
        if key == "/git/refs":
            assert self.data is None and payload == {"ref":"refs/heads/memory-data","sha":"b"*40}
            self.data = payload["sha"]
            return {"object":{"sha":self.data}}
        raise AssertionError(path)


class SetupTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.dest = self.base / "new"
        self.hub = FixtureHub(self.base)
        self.enterContext(patch.dict(install.CONFIG, repository=install.PLACEHOLDER))
        self.enterContext(patch.object(repository, "REPO", install.PLACEHOLDER))
        self.enterContext(patch.object(install, "git", self.hub.git))

    def setup_store(self, request=None):
        return install.setup(self.dest, confirm_owner=LOGIN, request=request or self.hub.api)

    def test_create_push_initialize_connect_and_remind(self):
        self.hub.taken.add(TARGET)
        receipt = self.setup_store()
        self.assertEqual(receipt["repository"], TARGET + "-2")
        self.assertEqual(receipt["owner_id"], USER["id"])
        self.assertEqual(self.hub.writes, ["user/repos","push","/git/trees","/git/commits","/git/refs"])
        self.assertEqual(receipt["data_commit"], self.hub.data)
        self.assertEqual(LOCAL_GIT(self.hub.remote,"rev-list","--all","--count"), "1")
        names = LOCAL_GIT(self.hub.remote, "ls-tree","--name-only","-r", self.hub.code).splitlines()
        self.assertEqual(set(names), set(install.FILES))
        self.assertEqual({p:json.loads(b) for p,b in self.hub.indexes.items()},init_data.plan())
        client = self.dest / "client"
        for key in install.PROMPTS:
            text = (client/f"chat-{key}.txt").read_text(encoding="utf-8")
            self.assertIn(receipt["repository"], text)
            self.assertIn(receipt["code_commit"], text)
        cfg = json.loads((client/"mcp.json").read_bytes())["mcpServers"]["personal_memory_v3"]
        self.assertEqual(Path(cfg["args"][0]), (self.dest/"store/v3/mcp_server.py").resolve())
        self.assertNotIn("--admin", cfg["args"])
        self.assertIn("自定义指令", receipt["next"])
        self.assertIn("粘贴", receipt["next"])

    def test_guided_cli_and_confirmation(self):
        run_setup = install.setup
        def offline(dest, name, owner):
            return run_setup(dest, name, owner, request=self.hub.api)
        with patch.object(install, "setup", side_effect=offline), patch.object(sys, "argv", ["install.py"]), \
                patch("sys.stdin.isatty", return_value=True), patch("sys.stdout", new_callable=StringIO) as out, \
                patch("builtins.input", side_effect=[str(self.dest), LOGIN]):
            install.main()
        self.assertIn("GitHub 个人账号", out.getvalue())
        receipt = json.loads(out.getvalue().split("\n", 1)[1])
        self.assertTrue(receipt["remote_writes"] and receipt["private_entry_verified"])
        self.assertTrue(Path(receipt["mcp_config"]).exists())
        self.assertIn("ChatGPT", receipt["next"])
        self.assertIn("chat-read-only.txt", receipt["next"])

    def test_login_mismatch_organization_missing_id_and_unsafe_name(self):
        for user in [{**USER, "login":"someone-else"}, {**USER, "type":"Organization"},
                     {**USER, "id":True}, {"login":LOGIN}, {"login":LOGIN, "id":12, "type":"Bot"}]:
            self.hub.user = user
            with self.subTest(user=user), self.assertRaises(PrivateRepositoryRequired):
                self.setup_store()
        self.hub.user = USER.copy()
        for bad in ["../bad","other/store","target.git","", "store?secret"]:
            with self.assertRaises(ValueError):
                install.setup(self.dest, bad, LOGIN, request=self.hub.api)
        self.assertFalse(self.hub.writes or self.dest.exists())

    def test_noninteractive_and_cancel_are_read_only(self):
        with patch("sys.stdin.isatty",return_value=False), self.assertRaises(ValueError):
            install.setup(self.dest,request=self.hub.api)
        with patch("sys.stdin.isatty",return_value=True), patch("builtins.input",return_value=""), \
                patch("builtins.print"), self.assertRaises(PrivateRepositoryRequired):
            install.setup(self.dest,request=self.hub.api)
        self.assertFalse(self.hub.writes or self.dest.exists())

    def test_reject_wrong_private_identity_at_creation(self):
        for patch_ in [{"owner":{**USER,"id":72}}, {"owner":{**USER,"type":"Organization"}},
                       {"owner":{**USER,"login":"another"}}, {"full_name":"other/store"},
                       {"private":False},{"visibility":"internal"},{"visibility":"public"},
                       {"fork":True},{"id":None},{"id":True}, {"owner":{}}]:
            with self.subTest(patch_=patch_), self.assertRaises(PrivateRepositoryRequired):
                OwnedStore.verify(Account.parse(USER),TARGET,{**PRIVATE,**patch_})

    def test_account_switch_before_create(self):
        def changed(path,*args,**kwargs):
            result = self.hub.api(path,*args,**kwargs)
            self.hub.user["id"] = 79
            return result
        with patch("install.initial_commit",return_value="a"*40), self.assertRaises(PrivateRepositoryRequired):
            self.setup_store(changed)
        self.assertFalse(self.hub.writes)

    def test_fail_closed_on_creation_error_or_changed_repository(self):
        for event in ["network", "public", "other_owner", "new_id", "nonempty"]:
            self.dest = self.base / event
            self.hub = FixtureHub(self.base)
            def change(path,*args,**kwargs):
                result = self.hub.api(path,*args,**kwargs)
                if path == "user/repos":
                    if event == "network":
                        raise Unavailable("ambiguous create response")
                    if event == "public":
                        result["private"] = False
                    if event == "other_owner":
                        self.hub.repo["owner"]["id"] += 1
                    if event == "new_id":
                        self.hub.repo["id"] += 1
                    if event == "nonempty":
                        self.hub.branches.append({"name":"main"})
                return result
            with self.subTest(event=event), patch("install.initial_commit",return_value="a"*40), \
                    self.assertRaises(Unavailable):
                self.setup_store(change)
            self.assertEqual(self.hub.writes, ["user/repos"])
            self.assertFalse((self.dest/"client").exists())

    def test_visibility_loss_after_push_blocks_data(self):
        def changed(path,*args,**kwargs):
            if self.hub.code:
                self.hub.repo["visibility"] = "public"
            return self.hub.api(path,*args,**kwargs)
        with self.assertRaises(Unavailable):
            self.setup_store(changed)
        self.assertEqual(self.hub.writes, ["user/repos","push"])
        self.assertFalse((self.dest/"client").exists())

    def test_swap_after_empty_check_prevents_first_push(self):
        def swapped(path,*args,**kwargs):
            result = self.hub.api(path,*args,**kwargs)
            if path.endswith("/branches"):
                self.hub.repo["id"] += 1
            return result
        with self.assertRaisesRegex(Unavailable, "identity changed"):
            self.setup_store(swapped)
        self.assertEqual(self.hub.writes, ["user/repos"])

    def test_identity_change_during_initialization_stops_before_refs(self):
        def changed(path,*args,**kwargs):
            result = self.hub.api(path,*args,**kwargs)
            if path.endswith("/git/commits"):
                self.hub.user["id"] += 1
            return result
        with self.assertRaises(Unavailable):
            self.setup_store(changed)
        self.assertEqual(self.hub.writes, ["user/repos","push","/git/trees","/git/commits"])
        self.assertFalse((self.dest/"client").exists())

    def test_failed_readback_produces_no_client_files(self):
        def changed(path,*args,**kwargs):
            result = self.hub.api(path,*args,**kwargs)
            if path.endswith("/git/refs"):
                self.hub.indexes["index/catalog.json"] = b"{}"
            return result
        with self.assertRaises(Unavailable):
            self.setup_store(changed)
        self.assertIsNotNone(self.hub.data)
        self.assertFalse((self.dest/"client").exists())

    def test_manual_initializer_checks_owner_too(self):
        self.hub.repo = deepcopy(PRIVATE)
        self.hub.user = {**USER, "id":88}
        remote = GitHub(request=self.hub.api, setup_target=TARGET)
        with patch.object(init_data, "REPO", TARGET), patch.object(init_data,"GitHub",return_value=remote), \
                self.assertRaises(PrivateRepositoryRequired):
            init_data.initialize(TARGET, "a"*40)
        self.assertFalse(self.hub.writes)
