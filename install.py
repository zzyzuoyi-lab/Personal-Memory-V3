"""Set up a personal GitHub store, or prepare and connect a private copy separately."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "v3"))
from repository import (Account, CONFIG, Conflict, GitHub, OID, OwnedStore, PLACEHOLDER,
                        PrivateRepositoryRequired, Unavailable, gh)

PROMPTS = {"full": "custom-instructions.zh-CN.txt", "compact": "compact.zh-CN.txt",
           "read-only": "read-only.zh-CN.txt"}
FILES = """
.gitignore AGENTS.md INSTALL.md LICENSE README.md install.py
chatgpt/custom-instructions.zh-CN.txt chatgpt/compact.zh-CN.txt chatgpt/read-only.zh-CN.txt
skills/memory-admin/SKILL.md skills/memory-admin/agents/openai.yaml
skills/personal-memory/SKILL.md skills/personal-memory/references/capture.md
skills/personal-memory/references/recall.md skills/personal-memory/references/specialized-skills.md
v3/PROTOCOL.md v3/RUNBOOK.md v3/config.json v3/context_rules.py v3/delivery.py
v3/init_data.py v3/mcp_server.py v3/method_approval.py v3/navigation.py v3/quality.py
v3/repository.py v3/requirements.txt v3/retrieval.py v3/review_pr.py v3/shared_memory.py
v3/shared_workbench.py v3/source_material.py v3/source_service.py v3/task_compiler.py
v3/verify.py v3/workbench.html
v3/schemas/candidate.schema.json v3/schemas/event.schema.json v3/schemas/index.schema.json
v3/schemas/memory.schema.json v3/schemas/source-layer.schema.json
v3/tests/fixtures.py v3/tests/test_method_approval.py v3/tests/test_portable.py
v3/tests/test_records.py v3/tests/test_snapshot_reads.py v3/tests/test_source_material.py
v3/tests/test_source_service.py v3/tests/test_install.py v3/tests/test_setup.py
""".split()


def checked_target(name):
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", name)
            or name.casefold() == PLACEHOLDER.casefold()):
        raise ValueError("Use the full name of your new private repository")
    return name


def outside_project(path):
    path = Path(path).resolve()
    if path.is_relative_to(ROOT) or any((a / ".git").exists() for a in [path, *path.parents]):
        raise ValueError("Choose a new path outside all Git worktrees")
    if path.exists():
        raise ValueError("Destination must not exist")
    return path


def template_file(name):
    path = ROOT / name
    if path.is_symlink() or path.resolve() != path or not path.is_file():
        raise ValueError("Expected a regular template file: " + name)
    return path.read_text(encoding="utf-8")


def template_contents(repository):
    target = checked_target(repository)
    if CONFIG["repository"] != PLACEHOLDER:
        raise ValueError("Start from an unconfigured public release")
    texts = {name: template_file(name) for name in FILES}
    texts["v3/config.json"] = json.dumps({**CONFIG, "repository":target}, indent=2) + "\n"
    return texts


def prepare(repository, dest):
    """Copy the allowlisted distribution only. Never clone private data or history."""
    destination = outside_project(dest)
    texts = template_contents(repository)
    destination.mkdir(parents=True, exist_ok=False, mode=0o700)
    for name, text in texts.items():
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf8", newline="\n") as handle:
            handle.write(text)
    return {"local_copy": str(destination), "files": len(texts), "remote_writes": False}


def render(repository, pin):
    target = checked_target(repository)
    if not OID.fullmatch(pin):
        raise ValueError("Provide the approved full main commit SHA")
    output = {}
    for key, name in PROMPTS.items():
        body = template_file("chatgpt/" + name)
        if body.count(PLACEHOLDER) != 1 or body.count("APPROVED_CODE_SHA") != 1:
            raise ValueError("Unexpected prompt placeholders")
        body = body.replace(PLACEHOLDER, target).replace("APPROVED_CODE_SHA", pin)
        if len(body) > (5000 if key == "full" else 1500):
            raise ValueError("Rendered instructions exceed the intended field size")
        output[key] = body
    return output


def connect(pin, dest):
    """Read-only GitHub preflight. Output is created only on success."""
    return connect_store(GitHub(), ROOT, pin, dest)


def connect_store(remote, store, pin, dest, *, expected=None, data_pin=None):
    output = outside_project(dest)
    binding = remote.verify_owned(expected)
    prompts = render(binding.full_name, pin)
    remote.verify_entrypoint(pin)
    commit = remote.head()
    if data_pin is not None and commit != data_pin:
        raise Conflict("Data branch changed after initialization")
    from shared_memory import validate
    root = remote.read(commit, CONFIG["index_root"])
    if not root or validate("index", root)["kind"] != "root" or root["data_ref"] != CONFIG["data_ref"]:
        raise Unavailable("Missing or invalid root index")
    catalog = remote.read(commit, "index/catalog.json")
    if not catalog or validate("index", catalog)["kind"] != "catalog":
        raise Unavailable("Missing or invalid catalog")
    if data_pin is not None and (root["domains"] or catalog["entries"]):
        raise Conflict("New store is not empty")
    config = {"mcpServers":{"personal_memory_v3":{
        "command":sys.executable,
        "args":[str(store / "v3/mcp_server.py"), "--db", str(output / "cache.sqlite"),
                "--protocol-sha", pin]}}}
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    for key, body in prompts.items():
        (output / ("chat-" + key + ".txt")).write_text(body, encoding="utf8", newline="\n")
    (output / "mcp.json").write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n",
                                      encoding="utf8", newline="\n")
    return {"private_entry_verified":True, "data_commit":commit, "remote_writes":False,
            "client_files":str(output),
            "next":"请在 ChatGPT 设置中连接 GitHub，仅授权自己的私库。到设置 → 个性化 → 自定义指令，"
                   "打开 client_files 目录中的 chat-full.txt、chat-compact.txt 或 chat-read-only.txt，"
                   "任选一份粘贴并保存，再开新对话验证。完整版和精简版均包含素材自动提交授权。"
                   "标准 GitHub 应用只读，写入另需获准工具。"}


def git(store, *args):
    # No inherited URL rewrites, hooks, alternate object stores or other Git credentials.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
               GIT_ALLOW_PROTOCOL="https", GH_HOST="github.com", GH_PROMPT_DISABLED="1")
    command = ["git", "-c", "core.autocrlf=false", "-c", "credential.helper=",
               "-c", "credential.helper=!gh auth git-credential", "-c", "http.followRedirects=false",
               "-c", "user.name=Personal Memory", "-c", "user.email=setup@personal-memory.invalid", *args]
    try:
        result = subprocess.run(command, cwd=store, env=env, capture_output=True,
                                stdin=subprocess.DEVNULL, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unavailable(f"Git {args[0]} unavailable or timed out") from exc
    if result.returncode:
        raise Unavailable(f"Git {args[0]} failed. Check Git installation and GitHub access")
    return result.stdout.decode("utf8").strip()


def initial_commit(store, repository):
    """Build and verify a single independent commit before creating any remote."""
    expected = template_contents(repository)
    git(store, "init", "--template=", "--initial-branch=main")
    git(store, "add", "--", *FILES)
    git(store, "commit", "-m", "Initialize private memory runtime")
    pin = git(store, "rev-parse", "HEAD")
    if not OID.fullmatch(pin) or git(store, "rev-list", "--parents", "-n", "1", pin) != pin:
        raise Conflict("Expected an independent code commit")
    objects = {}
    for line in git(store, "ls-tree", "-r", pin).splitlines():
        info, name = line.split("\t", 1)
        objects[name] = info
    if objects.keys() != expected.keys():
        raise Conflict("Initial file list differs from the template")
    for name, text in expected.items():
        data = text.encode("utf8")
        oid = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        if objects[name] != "100644 blob " + oid:
            raise Conflict("Initial content differs from the template")
    url = f"https://github.com/{repository}.git"
    git(store, "remote", "add", "origin", url)
    return pin


def choose_name(account, name, request):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", name) or name.lower().endswith(".git"):
        raise ValueError("Specify a repository name, without an owner, URL or .git suffix")
    for i in range(1, 11):
        suffix = "" if i == 1 else f"-{i}"
        target = checked_target(f"{account.login}/{name[:100-len(suffix)]}{suffix}")
        if request("repos/" + target, missing=True) is None:
            return target
    raise Conflict("Choose another --name. No existing repository will be reused")


def setup(dest, name="personal-memory-store", confirm_owner=None, *, request=gh):
    """Create only under the authenticated user. Never adopt or overwrite another store."""
    if CONFIG["repository"] != PLACEHOLDER:
        raise ValueError("Run setup from an unconfigured release")
    if confirm_owner is None and not sys.stdin.isatty():
        raise ValueError("Non-interactive setup requires --confirm-owner LOGIN")
    home = outside_project(dest)
    try:
        account = Account.parse(request("user"))
    except (PrivateRepositoryRequired, Unavailable) as exc:
        raise PrivateRepositoryRequired(
            "无法核验 GitHub 个人账号。请检查网络和 gh auth status --hostname github.com，"
            "需要登录时请本人执行 gh auth login --hostname github.com。") from exc
    if confirm_owner is not None and confirm_owner != account.login:
        raise PrivateRepositoryRequired("Confirmed login does not match the active GitHub user")
    target = choose_name(account, name, request)
    if confirm_owner is None:
        print(f"将为 GitHub 个人账号 {account.login}（ID {account.id}）新建私有仓库 {target}，"
              f"只上传模板并初始化空库。本机目录为 {home}。")
        confirm_owner = input("请输入自己的 GitHub 登录名确认，直接回车取消：").strip()
        if confirm_owner != account.login:
            raise PrivateRepositoryRequired("Account not confirmed. No changes made")

    # Check dependencies, template and client prompts before the first GitHub write.
    from init_data import initialize_store, plan
    import mcp_server  # noqa: F401 - verify the interpreter can load the MCP server before creation
    plan()
    remote = GitHub(request=request, setup_target=target)
    store, client = home / "store", home / "client"
    home.mkdir(mode=0o700, parents=True, exist_ok=False)
    prepare(target, store)
    pin = initial_commit(store, target)
    render(target, pin)
    if Account.parse(request("user")) != account:
        raise PrivateRepositoryRequired("GitHub account changed before repository creation")

    stage = "创建私库"
    try:
        created = request("user/repos", {"name": target.split("/")[1], "private": True, "auto_init": False})
        binding = OwnedStore.verify(account, target, created)
        stage = "核对私库并上传模板"
        remote.verify_owned(binding)
        if request(remote.base + "/branches") != []:
            raise Conflict("Expected a new repository with no branches")
        url = f"https://github.com/{target}.git"
        if git(store, "remote", "get-url", "--push", "--all", "origin") != url:
            raise Conflict("Unexpected Git push target")
        remote.verify_owned(binding)
        git(store, "push", url, pin + ":refs/heads/main")
        stage = "验证代码并初始化数据"
        data = initialize_store(remote, pin, binding)
        stage = "回读数据并生成客户端配置"
        result = connect_store(remote, store, pin, client, expected=binding, data_pin=data["commit"])
    except (OSError, ValueError, Conflict, PrivateRepositoryRequired, Unavailable) as exc:
        raise Unavailable(f"{stage}未完成。请核对 {target} 和 {home} 的现状，"
                          f"不要重复建库或覆盖数据。{exc}") from exc
    result["remote_writes"] = True
    return {"repository": target, "repository_url": f"https://github.com/{target}",
            "owner_id": account.id, "repository_id": binding.id, "private": True,
            "code_commit": pin, "store": str(store), "mcp_config": str(client / "mcp.json"), **result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="step", required=True)
    create = sub.add_parser("setup", help="Create your own private repository and initialize empty storage")
    create.add_argument("--dest", type=Path, help="New directory for store/ and client/")
    create.add_argument("--name", default="personal-memory-store", help="New repository name without owner")
    create.add_argument("--confirm-owner", metavar="LOGIN", help="Expected personal login for unattended setup")
    prepare_cmd = sub.add_parser("prepare", help="Create an untracked private working copy")
    prepare_cmd.add_argument("--repository", required=True)
    prepare_cmd.add_argument("--dest", type=Path, required=True)
    connect_cmd = sub.add_parser("connect", help="Verify a private deployment and render local settings")
    connect_cmd.add_argument("--protocol-sha", required=True)
    connect_cmd.add_argument("--dest", type=Path, required=True)
    args = parser.parse_args(sys.argv[1:] or ["setup"])
    try:
        if args.step == "setup":
            if args.dest is None:
                if not sys.stdin.isatty():
                    parser.error("Non-interactive setup requires --dest NEW_DIRECTORY")
                args.dest = Path(input("请选择一个尚不存在的安装目录：").strip()).expanduser()
            result = setup(args.dest, args.name, args.confirm_owner)
        elif args.step == "prepare":
            result = prepare(args.repository, args.dest)
        else:
            result = connect(args.protocol_sha, args.dest)
    except (EOFError, ImportError, OSError, ValueError, Conflict, PrivateRepositoryRequired, Unavailable) as error:
        parser.exit(2, str(error) + "\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
