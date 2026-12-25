"""Immutable ref snapshots, GitHub compare-and-swap, and a scoped local cache."""
import base64
from collections import OrderedDict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
from threading import RLock
from time import monotonic
from urllib.parse import quote

OID = re.compile(r"[0-9a-f]{40}")
PATH = re.compile(r"[a-z0-9][a-z0-9/_\-.]*\.json")
CONFIG = json.loads(Path(__file__).with_name("config.json").read_text(encoding="utf-8"))
REPO = CONFIG["repository"]
PLACEHOLDER = "OWNER/PRIVATE_REPO"


def require_target(repo):
    """Refuse unsafe identifiers before any request or GraphQL interpolation."""
    if (not isinstance(repo, str) or repo.casefold() == PLACEHOLDER.casefold()
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}", repo)
            or repo.split("/")[1] in {".", ".."}):
        raise PrivateRepositoryRequired("Configure a private OWNER/REPO in v3/config.json")
    if CONFIG.get("protocol_ref") != "main" or CONFIG.get("data_ref") != "memory-data":
        raise PrivateRepositoryRequired("Use main for code and memory-data for data")


CAS = """mutation($input:CreateCommitOnBranchInput!) {
    createCommitOnBranch(input:$input) { commit { oid } }
}"""


class Unavailable(RuntimeError):
    pass


class Conflict(RuntimeError):
    pass


class PrivateRepositoryRequired(RuntimeError):
    pass


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def stamp():
    return datetime.now(timezone.utc).isoformat()


def safe_path(path):
    if not PATH.fullmatch(path) or any(part in {"", ".", ".."} for part in path.split("/")):
        raise ValueError("invalid storage path")
    return path


def gh(path, payload=None, missing=False, method="POST"):
    args = ["gh", "api", "--hostname", "github.com", path]
    if payload is not None:
        args.extend(["--method", method, "--input", "-"])
    is_read = payload is None or (path=="graphql" and payload.get("query","").startswith("query "))
    attempts = 2 if is_read else 1
    for attempt in range(attempts):
        try:
            result = subprocess.run(args, input=canonical(payload) if payload is not None else None,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=25, check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            if attempt+1<attempts:
                continue
            raise Unavailable("GitHub API unavailable") from error
        if result.returncode==0 or not re.search(
                rb"(?i)timeout|timed out|connection|connecting|EOF|HTTP 50[0234]|wsarecv",result.stderr):
            break
    if result.returncode:
        if missing and re.search(rb"\(HTTP 404\)", result.stderr):
            return None
        if is_read and (re.search(rb"\(HTTP 40[134]\)", result.stderr)
                        or b"Could not resolve to a Repository" in result.stderr):
            raise PrivateRepositoryRequired("private repository access not verified")
        # Server errors may echo private payloads. Return classifications only.
        if b"expectedHeadOid" in result.stderr or b"expected branch to point" in result.stderr.lower():
            raise Conflict("head changed")
        raise Unavailable("GitHub rejected the request or is unavailable")
    try:
        return json.loads(result.stdout)
    except ValueError as error:
        raise Unavailable("invalid GitHub response") from error


@dataclass(frozen=True)
class Account:
    login: str
    id: int

    @classmethod
    def parse(cls, user):
        if (not isinstance(user, dict) or user.get("type") != "User"
                or not isinstance(user.get("login"), str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", user["login"])
                or type(user.get("id")) is not int or user["id"] <= 0):
            raise PrivateRepositoryRequired("Cannot verify a personal GitHub account")
        return cls(user["login"], user["id"])


@dataclass(frozen=True)
class OwnedStore:
    account: Account
    full_name: str
    id: int

    @classmethod
    def verify(cls, account, full_name, meta):
        if (not isinstance(meta, dict) or meta.get("full_name") != full_name
                or full_name.split("/")[0] != account.login
                or Account.parse(meta.get("owner")) != account
                or type(meta.get("id")) is not int or meta["id"] <= 0
                or meta.get("private") is not True or meta.get("visibility") != "private"
                or meta.get("fork") is not False):
            raise PrivateRepositoryRequired("Expected a private, non-fork repository owned by the active user")
        return cls(account, full_name, meta["id"])


class GitHub:
    def __init__(self, ref=None, request=gh, *, setup_target=None):
        if setup_target is not None and REPO != PLACEHOLDER:
            raise PrivateRepositoryRequired("A configured installation cannot redirect its repository")
        self.repo = REPO if setup_target is None else setup_target
        require_target(self.repo)
        self.ref = ref or CONFIG["data_ref"]
        if self.ref != CONFIG["data_ref"] and not re.fullmatch(r"memory-v3-(?:test-[a-z0-9-]{1,45}|review-r-[a-f0-9]{32})", self.ref):
            raise ValueError("ref must be the configured data ref or an explicit V3.1 test ref")
        self.request = request
        self.base = "repos/" + self.repo
        self._lock = RLock()
        self._last_check = None
        self._trees = OrderedDict()
        self._objects = OrderedDict()

    def _query(self, fields):
        owner, name = self.repo.split("/")
        query = ('query {repository(owner:"%s",name:"%s"){ nameWithOwner isPrivate visibility %s }}'
                 % (owner, name, fields))
        try:
            result = self.request("graphql", {"query":query})
        except PrivateRepositoryRequired:
            with self._lock:
                self._last_check = None
            raise
        repo = (result.get("data") or {}).get("repository")
        if (not repo or repo.get("nameWithOwner") != self.repo
                or repo.get("isPrivate") is not True or repo.get("visibility") != "PRIVATE"):
            with self._lock:
                self._last_check = None
            raise PrivateRepositoryRequired("private repository identity not verified")
        if result.get("errors"):
            raise Unavailable("incomplete private GitHub response")
        return repo

    def private(self):
        meta = self.request(self.base)
        if (not isinstance(meta, dict) or meta.get("full_name") != self.repo
                or meta.get("private") is not True or meta.get("visibility") != "private"):
            with self._lock:
                self._last_check = None
            raise PrivateRepositoryRequired("private repository identity not verified")
        return meta

    def verify_owned(self, expected=None):
        """Bind bootstrap operations to the same authenticated person and repository ID."""
        account = Account.parse(self.request("user"))
        if expected is not None and account != expected.account:
            raise PrivateRepositoryRequired("Active GitHub account changed during setup")
        current = OwnedStore.verify(account, self.repo, self.private())
        if expected is not None and expected != current:
            raise PrivateRepositoryRequired("Repository identity changed during setup")
        return current

    def head(self):
        # One authenticated round trip also binds the private repository to its head.
        with self._lock:
            self._last_check = None
            started = monotonic()
            repo = self._query('ref(qualifiedName:"refs/heads/%s"){target{oid}}' % self.ref)
            commit = ((repo.get("ref") or {}).get("target") or {}).get("oid")
            if not isinstance(commit, str) or not OID.fullmatch(commit):
                raise Unavailable("invalid or missing data ref")
            self._last_check = (commit, stamp(), started)
            return commit

    def recent_head(self, seconds):
        """An explicit, bounded snapshot for memory reads. Never a write or source precondition."""
        with self._lock:
            if self._last_check and monotonic() - self._last_check[2] < seconds:
                return self._last_check[:2]
            return None

    def verify_entrypoint(self,expected_sha=None,*,allow_workspace_updates=False):
        """Verify the approved runtime against the configured private code branch."""
        ref = CONFIG["protocol_ref"]
        if allow_workspace_updates:
            if not expected_sha or not OID.fullmatch(expected_sha):
                raise Unavailable("workspace updates require a pinned protocol SHA")
            data = self._query('ref(qualifiedName:"refs/heads/%s"){target{oid}} '
                               'config:object(expression:"%s:v3/config.json"){oid ... on Blob{isTruncated byteSize text}}'
                               % (ref,expected_sha))
            pinned = ((data.get("ref") or {}).get("target") or {}).get("oid")
            remote = self._decode_blob(data.get("config"))
        else:
            self.private()
            info = self.request(self.base + "/git/ref/heads/" + quote(ref, safe="/"), missing=True)
            pinned = ((info or {}).get("object") or {}).get("sha")
        if not isinstance(pinned,str) or not OID.fullmatch(pinned):
            raise Unavailable("configured protocol ref is unavailable")
        if expected_sha is not None and pinned!=expected_sha:
            if not allow_workspace_updates or not OID.fullmatch(expected_sha):
                raise Unavailable("configured release SHA does not match the approved code ref")
            # Temporary collaboration files can advance HEAD. Check complete Git trees,
            # including schemas and Skills, never a truncated list of changed files.
            paths = ("v3","skills","AGENTS.md")
            fields = [f'{prefix}{i}:object(expression:"{sha}:{path}"){{oid}}'
                      for prefix,sha in (("old",expected_sha),("new",pinned))
                      for i,path in enumerate(paths)]
            objects = self._query(" ".join(fields))
            for i in range(len(paths)):
                old = (objects.get(f"old{i}") or {}).get("oid")
                new = (objects.get(f"new{i}") or {}).get("oid")
                if not old or not OID.fullmatch(old) or old != new:
                    raise Unavailable("runtime differs from approved release")
        if not allow_workspace_updates:
            remote = self.read(pinned,"v3/config.json")
        fields = ("protocol_ref","protocol_path","data_ref","schema_version","index_root")
        if (not isinstance(remote, dict) or remote.get("repository") != self.repo
                or any(remote.get(field)!=CONFIG[field] for field in fields)):
            raise Unavailable("remote protocol version or pointer mismatch")
        return pinned

    def read(self, commit, path):
        result = self.request(self.base + "/contents/" + quote(safe_path(path), safe="/")
                              + "?ref=" + commit, missing=True)
        if result is None:
            return None
        if result.get("encoding") != "base64" or result.get("type") != "file":
            raise Unavailable("expected a versioned JSON file")
        try:
            document = base64.b64decode(result["content"], validate=False)
            oid = hashlib.sha1(b"blob " + str(len(document)).encode() + b"\0" + document).hexdigest()
            if oid != result["sha"]:
                raise ValueError("blob hash mismatch")
            return json.loads(document)
        except (ValueError, KeyError) as error:
            raise Unavailable("invalid versioned JSON") from error

    def tree(self, commit):
        if not OID.fullmatch(commit):
            raise ValueError("invalid tree commit")
        with self._lock:
            if commit in self._trees:
                return self._trees[commit]
        result = self.request(self.base + "/git/trees/" + commit + "?recursive=1")
        if result.get("truncated") is not False or result.get("sha") != commit:
            raise Unavailable("GitHub tree truncated; review requires a complete tree")
        tree = {e["path"]: e["sha"] for e in result["tree"] if e["type"] == "blob"}
        with self._lock:
            self._trees[commit] = tree
            while len(self._trees) > 2:
                self._trees.popitem(last=False)
        return tree

    def paths(self, commit, prefix):
        return sorted(safe_path(path) for path in self.tree(commit) if path.startswith(prefix))

    @staticmethod
    def _decode_blob(blob):
        if not isinstance(blob,dict) or blob.get("isTruncated") is not False or not isinstance(blob.get("text"),str):
            raise Unavailable("expected a complete UTF-8 blob")
        raw = blob["text"].encode("utf-8")
        oid = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        if len(raw)!=blob.get("byteSize") or oid!=blob.get("oid"):
            raise Unavailable("batch blob integrity mismatch")
        try:
            return json.loads(raw)
        except ValueError as error:
            raise Unavailable("invalid versioned JSON") from error

    def read_many(self, commit, paths):
        """Fetch selected immutable JSON documents. Never cache source payloads or the inbox."""
        if not OID.fullmatch(commit):
            raise ValueError("invalid snapshot commit")
        selected = list(dict.fromkeys(safe_path(path) for path in paths))
        result = {}
        with self._lock:
            tree = self._trees.get(commit)
            if tree is not None:
                for path in selected:
                    oid = tree.get(path)
                    if oid is None:
                        result[path] = None
                    elif oid in self._objects:
                        result[path] = json.loads(self._objects[oid])
        missing = [path for path in selected if path not in result]
        for start in range(0, len(missing), 64):
            group = missing[start:start+64]
            fields = [f'b{i}:object(expression:"{commit}:{path}")'
                      '{oid ... on Blob{isTruncated byteSize text}}'
                      for i,path in enumerate(group)]
            repo = self._query(" ".join(fields))
            for i,path in enumerate(group):
                key = f"b{i}"
                if key not in repo:
                    raise Unavailable("partial blob response")
                blob = repo[key]
                if blob is None:
                    if tree is not None and path in tree:
                        raise Unavailable("missing versioned blob")
                    result[path] = None
                    continue
                result[path] = self._decode_blob(blob)
                oid = blob["oid"]
                if tree is not None and tree.get(path)!=oid:
                    raise Unavailable("blob does not match the pinned tree")
                if path.startswith(("index/","memory/","sources/index/","sources/records/",
                                    "sources/state/","sources/links/","sources/reverse/")) and blob["byteSize"] <= 65536:
                    with self._lock:
                        self._objects[oid] = blob["text"]
                        while len(self._objects) > 1536:
                            self._objects.popitem(last=False)
        return result

    def apply(self, expected, changes, message):
        if self.ref.startswith("memory-v3-review-") and (
                len(changes)!=1 or any(not p.startswith("proposals/") or v is None for p,v in changes.items())):
            raise ValueError("review branches may write one proposal file only")
        self.private()
        for path in changes:
            safe_path(path)
        ref_info = self.request(self.base + "/git/ref/heads/" + quote(self.ref, safe="/"))
        if ref_info["object"]["sha"] != expected:
            raise Conflict("remote head advanced; retry or re-review")
        data = {"input": {
            "branch": {"id": ref_info["node_id"]},
            "expectedHeadOid": expected,
            "message": {"headline": message},
            "fileChanges": {
                "additions": [{"path":p, "contents":base64.b64encode(canonical(v)+b"\n").decode()}
                              for p,v in changes.items() if v is not None],
                "deletions": [{"path":p} for p,v in changes.items() if v is None],
            },
        }}
        try:
            result = self.request("graphql", {"query":CAS,"variables":data})
            commit = result["data"]["createCommitOnBranch"]["commit"]["oid"]
            with self._lock:
                self._last_check = None
            return commit
        except (Unavailable, KeyError, TypeError) as error:
            if self.head() != expected:
                raise Conflict("remote head advanced; retry or re-review") from error
            raise Unavailable("atomic write could not be verified") from error


class Cache:
    """Every key is scoped by remote ref, so offline writes cannot cross into another ref."""
    def __init__(self, path, ref):
        self.path = Path(path)
        self.scope = f"{REPO}:{ref}"
        self._view = None
        self._view_lock = RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS heads(scope TEXT PRIMARY KEY, commit_id TEXT, at TEXT);
              CREATE TABLE IF NOT EXISTS blobs(scope TEXT, commit_id TEXT, path TEXT, body TEXT,
                   PRIMARY KEY(scope,commit_id,path));
              CREATE TABLE IF NOT EXISTS outbox(scope TEXT, path TEXT, body TEXT, PRIMARY KEY(scope,path));
              CREATE TABLE IF NOT EXISTS embeddings(model TEXT, id TEXT, rev INTEGER, digest TEXT,
                   vec TEXT, PRIMARY KEY(model,id,rev,digest));
            """)

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            yield db

    def head(self, value=None):
        with self.db() as db:
            if value:
                db.execute("INSERT OR REPLACE INTO heads VALUES(?,?,?)", (self.scope,value,stamp()))
                # Keep touched blobs for the two latest cached commits.
                db.execute("""DELETE FROM blobs WHERE scope=? AND commit_id NOT IN
                  (SELECT commit_id FROM blobs WHERE scope=? GROUP BY commit_id ORDER BY max(rowid) DESC LIMIT 2)
                  AND commit_id != ?""",(self.scope,self.scope,value))
            row = db.execute("SELECT commit_id,at FROM heads WHERE scope=?", (self.scope,)).fetchone()
        return row

    def blob(self, commit, path):
        with self.db() as db:
            row = db.execute("SELECT body FROM blobs WHERE scope=? AND commit_id=? AND path=?",
                             (self.scope,commit,path)).fetchone()
        return (True,json.loads(row[0])) if row else (False,None)

    def save_blob(self, commit, path, value):
        self.save_many(commit, {path:value})

    def load_many(self, commit, paths):
        result = {}
        with self.db() as db:
            for start in range(0, len(paths), 400):
                group = paths[start:start+400]
                placeholders = ",".join("?" for _ in group)
                rows = db.execute("SELECT path,body FROM blobs WHERE scope=? AND commit_id=? "
                                  f"AND path IN ({placeholders})", (self.scope,commit,*group))
                result.update((path,json.loads(value)) for path,value in rows)
        return result

    def save_many(self, commit, documents):
        with self.db() as db:
            db.executemany("INSERT OR REPLACE INTO blobs VALUES(?,?,?,?)",
                           ((self.scope,commit,path,canonical(doc).decode()) for path,doc in documents.items()))

    def view(self, commit):
        # In-flight readers retain their own immutable generation when another ref check wins.
        with self._view_lock:
            if self._view is None or self._view.commit != commit:
                self._view = ReadView(commit)
            return self._view

    def stage(self,path,item):
        with self.db() as db:
            db.execute("INSERT OR IGNORE INTO outbox VALUES(?,?,?)", (self.scope,path,canonical(item).decode()))
            return json.loads(db.execute("SELECT body FROM outbox WHERE scope=? AND path=?",
                                         (self.scope,path)).fetchone()[0])

    def pending(self,limit):
        with self.db() as db:
            return [(p,json.loads(v)) for p,v in db.execute("SELECT path,body FROM outbox WHERE scope=? ORDER BY rowid LIMIT ?",
                                                          (self.scope,limit))]

    def sent(self,path):
        with self.db() as db:
            db.execute("DELETE FROM outbox WHERE scope=? AND path=?", (self.scope,path))


class ReadView:
    """Commit-local, internal read models. No queries, pending items or source text."""
    def __init__(self, commit):
        self.commit = commit
        self.lock = RLock()
        self.documents = {}
        self.validated = set()
        self.compiled = {}

    def once(self, key, build):
        with self.lock:
            if key not in self.compiled:
                self.compiled[key] = build()
            return self.compiled[key]


class Snapshot:
    def __init__(self, remote, cache, offline=False, *, max_age_seconds=0):
        if type(max_age_seconds) is not int or not 0 <= max_age_seconds <= 60:
            raise ValueError("snapshot window must be 0–60 seconds")
        self.remote = remote
        self.cache = cache
        self.freshness = "fresh"
        row = None
        if max_age_seconds and offline and hasattr(remote, "recent_head"):
            row = remote.recent_head(max_age_seconds)
        if row:
            self.freshness = "snapshot"
            self.commit,self.checked_at = row
        else:
            try:
                self.commit, self.checked_at = cache.head(remote.head())
            except Unavailable:
                self.freshness = "stale"
                row = cache.head() if offline else None
                if row is None:
                    raise
                self.commit,self.checked_at = row
        self.view = cache.view(self.commit)
        self._transient = {}
        self.query_vectors = {}

    def stage_reads(self, paths):
        """Coalesce review reads without persisting raw candidates or missing paths."""
        if self.freshness!="fresh" or not hasattr(self.remote,"read_many"):
            return
        wanted=list(dict.fromkeys(p for p in paths if p not in self._transient))
        if wanted:
            self._transient.update(self.remote.read_many(self.commit,wanted))

    def prefetch(self, paths):
        """Load only index pages and requested cards. Keep source metadata in RAM only."""
        with self.view.lock:
            docs = self.view.documents
            wanted = list(dict.fromkeys(safe_path(p) for p in paths if p not in docs))
            if not wanted:
                return
            persistent = []
            for path in wanted:
                if path.startswith(("memory/", "index/")):
                    persistent.append(path)
                elif not path.startswith(("sources/index/", "sources/state/", "sources/records/",
                                           "sources/reverse/", "sources/links/")):
                    raise ValueError("path not eligible for read acceleration")
            local = self.cache.load_many(self.commit,persistent) if persistent else {}
            missing = [path for path in wanted if path not in local]
            if missing:
                if self.freshness == "stale":
                    raise Unavailable("snapshot not available offline")
                if hasattr(self.remote, "read_many"):
                    fetched = self.remote.read_many(self.commit,missing)
                else:
                    fetched = {p:self.remote.read(self.commit,p) for p in missing}
                if fetched.keys() != set(missing):
                    raise Unavailable("incomplete batch")
                save = {p:fetched[p] for p in persistent if p in fetched}
                if save:
                    self.cache.save_many(self.commit,save)
                local.update(fetched)
            docs.update(local)

    def document(self, path, kind=None):
        """Internal immutable reference. Never return its mutable fields directly to a caller."""
        with self.view.lock:
            if path not in self.view.documents:
                self.prefetch([path])
            value = self.view.documents[path]
            if kind and value is not None and (kind,path) not in self.view.validated:
                from shared_memory import validate
                validate(kind,value)
                self.view.validated.add((kind,path))
            return value

    def read(self,path):
        if path in self._transient:
            return self._transient[path]
        found,value = self.cache.blob(self.commit,path)
        if not found:
            if self.freshness == "stale":
                raise Unavailable("requested path is not cached for the last known commit")
            value = self.remote.read(self.commit,path)
            self.cache.save_blob(self.commit,path,value)
        return value

    def metadata(self):
        return {"commit":self.commit,"freshness":self.freshness,"checked_at":self.checked_at,"data_ref":self.remote.ref}
