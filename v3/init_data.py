"""Preview an empty data branch. Only --apply with a confirmed private target can create it."""
import argparse
import json

from repository import CONFIG, Conflict, GitHub, OID, PrivateRepositoryRequired, REPO, Unavailable
from shared_memory import build_index


def plan():
    return build_index([], CONFIG["data_ref"])


def initialize(confirm_repository, protocol_sha):
    if confirm_repository != REPO or not OID.fullmatch(protocol_sha or ""):
        raise ValueError("Confirm the exact configured repository and approved 40-character code SHA")
    return initialize_store(GitHub(), protocol_sha)


def initialize_store(remote, protocol_sha, expected=None):
    """Both automatic and manual installs require the active owner before writing."""
    if not OID.fullmatch(protocol_sha or "") or remote.ref != CONFIG["data_ref"]:
        raise ValueError("Expected the approved code commit and configured data branch")
    binding = remote.verify_owned(expected)
    remote.verify_entrypoint(protocol_sha)
    if remote.request(remote.base + "/git/ref/heads/" + remote.ref, missing=True) is not None:
        raise Conflict("Data branch already exists. No changes made.")
    files = plan()

    def create(endpoint, payload):
        remote.verify_owned(binding)
        return remote.request(remote.base + "/git/" + endpoint, payload)

    def create_object(endpoint, payload):
        result = create(endpoint, payload)
        oid = result.get("sha") if isinstance(result, dict) else None
        if not isinstance(oid, str) or not OID.fullmatch(oid):
            raise Unavailable("Invalid object ID during initialization")
        return oid

    tree = create_object("trees", {"tree": [
        {"path": path, "mode": "100644", "type": "blob",
         "content": json.dumps(body, ensure_ascii=False, sort_keys=True) + "\n"}
        for path, body in sorted(files.items())
    ]})
    commit = create_object("commits", {"parents": [], "tree": tree,
                                       "message": "Initialize empty V3 indexes"})
    # Create only. A competing initializer will cause a conflict, never an update.
    create("refs", {"ref": "refs/heads/" + remote.ref, "sha": commit})
    remote.verify_owned(binding)
    if remote.head() != commit or any(remote.read(commit, k) != v for k, v in files.items()):
        raise Unavailable("Branch creation attempted. Verify its head and indexes before proceeding.")
    return {"writes": True, "data_ref": remote.ref, "commit": commit, "verified": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Create a new branch, never update an existing one")
    parser.add_argument("--confirm-repository", metavar="OWNER/REPO")
    parser.add_argument("--protocol-sha", metavar="SHA")
    args = parser.parse_args()
    try:
        if args.apply:
            result = initialize(args.confirm_repository, args.protocol_sha)
        else:
            result = {"writes": False, "data_ref": CONFIG["data_ref"], "files": plan()}
    except (Conflict, PrivateRepositoryRequired, Unavailable, ValueError) as exc:
        parser.exit(2, str(exc) + "\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
