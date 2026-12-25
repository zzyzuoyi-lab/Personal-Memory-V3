"""Prepare a clean private checkout or verify it and emit local client settings.

Remote repository creation and the single initial push belong to the installing
agent. This helper does not create repositories, push code or edit global config.
"""
import argparse
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "v3"))
from repository import CONFIG, GitHub, OID, PLACEHOLDER, PrivateRepositoryRequired, Unavailable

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
v3/tests/test_source_service.py v3/tests/test_install.py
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


def prepare(repository, dest):
    """Copy the allowlisted distribution only. Never clone private data or history."""
    target = checked_target(repository)
    if CONFIG["repository"] != PLACEHOLDER:
        raise ValueError("Start from an unconfigured public release")
    destination = outside_project(dest)
    texts = {name: template_file(name) for name in FILES}
    texts["v3/config.json"] = json.dumps({**CONFIG, "repository":target}, indent=2) + "\n"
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
    output = outside_project(dest)
    prompts = render(CONFIG["repository"], pin)
    remote = GitHub()
    remote.verify_entrypoint(pin)
    commit = remote.head()
    from shared_memory import validate
    root = remote.read(commit, CONFIG["index_root"])
    if not root or validate("index", root)["kind"] != "root" or root["data_ref"] != CONFIG["data_ref"]:
        raise Unavailable("Missing or invalid root index")
    catalog = remote.read(commit, "index/catalog.json")
    if not catalog or validate("index", catalog)["kind"] != "catalog":
        raise Unavailable("Missing or invalid catalog")
    config = {"mcpServers":{"personal_memory_v3":{
        "command":sys.executable,
        "args":[str(ROOT / "v3/mcp_server.py"), "--db", str(output / "cache.sqlite"),
                "--protocol-sha", pin]}}}
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    for key, body in prompts.items():
        (output / ("chat-" + key + ".txt")).write_text(body, encoding="utf8", newline="\n")
    (output / "mcp.json").write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n",
                                      encoding="utf8", newline="\n")
    return {"private_entry_verified":True, "data_commit":commit, "remote_writes":False,
            "client_files":str(output),
            "next":"请连接 ChatGPT 的 GitHub 应用，仅授权自己的私库，再到设置 → 个性化 → 自定义指令粘贴一种生成的提示词。完整版和精简版均包含素材自动提交授权。标准 GitHub 应用只读，写入另需获准工具。"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="step", required=True)
    prepare_cmd = sub.add_parser("prepare", help="Create an untracked private working copy")
    prepare_cmd.add_argument("--repository", required=True)
    prepare_cmd.add_argument("--dest", type=Path, required=True)
    connect_cmd = sub.add_parser("connect", help="Verify a private deployment and render local settings")
    connect_cmd.add_argument("--protocol-sha", required=True)
    connect_cmd.add_argument("--dest", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = (prepare(args.repository, args.dest) if args.step == "prepare"
                  else connect(args.protocol_sha, args.dest))
    except (OSError, ValueError, PrivateRepositoryRequired, Unavailable) as error:
        parser.exit(2, str(error) + "\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
