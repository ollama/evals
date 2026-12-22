import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

from .common import digest, now, read_json, slug, write_json

SOURCE_WARNING_BYTES = 30_000_000
BATCH_BYTES = 8_000_000
MAX_DIFF_BYTES = 250_000
CONTROL_NAMES = {"agents.md", "claude.md", "gemini.md", "opencode.json", "opencode.jsonc",
                 ".gitmodules", ".gitconfig", ".npmrc", ".pypirc", ".netrc"}
CONTROL_DIRS = {".git", ".opencode", ".claude", ".codex", ".agents", "node_modules", ".venv"}
SECRET_DIRS = {".aws", ".ssh", ".gnupg", ".kube", ".secrets", ".azure"}
SECRET_NAMES = {".env", ".envrc", ".git-credentials", ".htpasswd", ".pgpass", ".my.cnf",
                "credentials", ".credentials", "secrets", ".dockercfg", "kubeconfig", "google-services.json",
                "googleservice-info.plist", "auth.json", "access_tokens.db", "credentials.db"}
KEY_EXTENSIONS = {".pem", ".key", ".p12", ".pfx", ".p8", ".ppk", ".jks", ".keystore", ".jwk"}
# Match data files and common provider-generated names, not source like credentials.py.
SECRET_FILE = re.compile(
    r"\.?(?:[\w.-]+[._-])?"
    r"(?:credentials?|(?:client[_-]?)?secrets?|tokens?|passwords?|api[_-]?keys?|"
    r"service[_-]?account(?:[_-]?(?:key|credentials))?|firebase[_-]?adminsdk|private[_-]?key)"
    r"(?:[._-][\w.-]+)?\.(?:json|ya?ml|toml|ini|cfg|conf|properties|xml|txt|csv|env|enc)"
    r"(?:\.(?:bak|old|backup))?"
)


def git(repo, *args, stdin=None):
    proc = subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
                           "-C", str(repo), *args], input=stdin, capture_output=True, timeout=90)
    if proc.returncode:
        raise ValueError(f"Git operation failed: {args[0]}. Check repository access and revisions.")
    return proc.stdout


def excluded(name):
    path = PurePosixPath(name.casefold())
    filename = path.name
    return (path.is_absolute() or ".." in path.parts
            or any(x in CONTROL_DIRS or x in SECRET_DIRS for x in path.parts)
            or filename in CONTROL_NAMES or filename in SECRET_NAMES
            or filename.startswith((".env.", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"))
            or path.suffix in KEY_EXTENSIONS or path.match(".docker/config.json")
            or filename.endswith((".tfstate", ".tfstate.backup", ".tfvars", ".tfvars.json"))
            or SECRET_FILE.fullmatch(filename) is not None)


def read_blobs(repo, pending):
    """Read one bounded batch. Git frames the raw contents with a header and newline."""
    requests = b"".join(oid + b"\n" for oid in pending)
    stream = io.BytesIO(git(repo, "cat-file", "--batch", stdin=requests))
    for oid, size in pending.items():
        if stream.readline().split() != [oid, b"blob", str(size).encode()]:
            raise ValueError("Git returned an unexpected snapshot object")
        content = stream.read(size)
        if len(content) != size or stream.read(1) != b"\n":
            raise ValueError("Git returned an incomplete snapshot object")
        yield oid, content


def batches(entries):
    # Bound both payload and header overhead, even for many tiny files.
    batch, total = [], 0
    for name, oid, size in entries:
        if batch and (total + size > BATCH_BYTES or len(batch) >= 4096):
            yield batch
            batch, total = [], 0
        batch.append((name, oid, size))
        total += size
    if batch:
        yield batch


def snapshot_entries(repo, entries, cache):
    for batch in batches(entries):
        pending = {oid: size for _, oid, size in batch if oid not in cache}
        contents = dict(read_blobs(repo, pending)) if pending else {}
        for name, oid, size in batch:
            yield name, oid, size, contents.get(oid)


def is_text(content):
    if b"\0" in content:
        return False
    try:
        content.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def reuse_file(original, target):
    # Only link within this private case. Each runner gets independent copies.
    try:
        target.hardlink_to(original)
    except OSError:
        with original.open("rb") as src, target.open("xb") as out:
            shutil.copyfileobj(src, out)


def snapshot(repo, revision, dest, cache, max_source_bytes, max_file_bytes):
    """Read Git objects. Never checkout, run filters/hooks, or follow symlinks."""
    sha = git(repo, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}").decode().strip()
    entries, skipped, oversized = [], [], []
    for entry in git(repo, "ls-tree", "-rlz", sha).split(b"\0"):
        if not entry:
            continue
        metadata, raw_name = entry.split(b"\t", 1)
        mode, kind, oid, raw_size = metadata.split()
        name = raw_name.decode("utf-8", errors="strict")
        if kind != b"blob" or mode not in (b"100644", b"100755") or excluded(name):
            skipped.append(name)
        elif int(raw_size) > max_file_bytes:
            oversized.append(name)
        else:
            entries.append((name, oid, int(raw_size)))

    dest.mkdir()
    copied, total = {}, 0
    for name, oid, size, content in snapshot_entries(repo, entries, cache):
        if oid not in cache and not is_text(content):
            cache[oid] = None
        if oid in cache and cache[oid] is None:
            skipped.append(name)
            continue
        total += size
        if max_source_bytes is not None and total > max_source_bytes:
            raise ValueError(f"{dest.name} exceeds --max-source-mb. Raise or omit the limit.")
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if oid in cache:
            original, metadata = cache[oid]
            reuse_file(original, target)
        else:
            with target.open("xb") as file:
                file.write(content)
            metadata = {"sha256": hashlib.sha256(content).hexdigest(), "lines": len(content.splitlines())}
            cache[oid] = (target, metadata)
        copied[name] = metadata
    return sha, copied, skipped, oversized, total


def single_review_kind(kinds):
    kinds = set(kinds)
    if not kinds <= {'pr', 'security'} or len(kinds) > 1:
        raise ValueError("Keep PR and security reviews in separate --state directories.")
    return next(iter(kinds), 'pr')


def review_kind(root, explicit=None, *, prepared=None):
    """Preparation can precede init. Both must agree with the first pinned change."""
    config = read_json(root / 'config.json') if (root / 'config.json').exists() else {}
    if config.get('workload') == 'bot':
        raise ValueError("Use prepare-bot for this experiment")
    if prepared is None:
        prepared = (read_json(p)['kind'] for p in (root / 'cases').glob('*/case.json'))
    kinds = set(prepared)
    configured = config.get('shortlist', {}).get('kind')
    kinds.update(k for k in (configured, explicit) if k is not None)
    return single_review_kind(kinds)


def prepare(root, repo, base, head, name, kind=None, mode="historical", max_source_mb=None, max_file_mb=1):
    kind = review_kind(root, kind)
    if max_source_mb is not None and (type(max_source_mb) is not int or max_source_mb < 1):
        raise ValueError("--max-source-mb must be a positive integer")
    if type(max_file_mb) is not int or max_file_mb < 1:
        raise ValueError("--max-file-mb must be a positive integer")
    max_source_bytes = None if max_source_mb is None else max_source_mb * 1_000_000
    max_file_bytes = max_file_mb * 1_000_000
    slug(name)
    target = root / "cases" / name
    if target.exists():
        raise ValueError(f"Case {name} exists; choose a new name to preserve previous inputs.")
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as scratch:
        tmp = Path(scratch)
        cache = {}
        base_sha, before, skipped_base, large_base, base_size = snapshot(
            repo, base, tmp / "before", cache, max_source_bytes, max_file_bytes)
        head_sha, after, skipped_head, large_head, head_size = snapshot(
            repo, head, tmp / "source", cache, max_source_bytes, max_file_bytes)
        changed = git(repo, "diff", "--name-only", "-z", "--no-renames", base_sha, head_sha).decode().split("\0")
        changed = [p for p in changed if p]
        # Failing is preferable to silently reviewing only part of the change.
        oversized = set(large_base + large_head)
        skipped = set(skipped_base + skipped_head) | oversized
        omitted_changes = [p for p in changed if p in skipped]
        if omitted_changes:
            message = "Changed files cannot be safely included: " + ", ".join(omitted_changes[:8])
            if oversized.intersection(omitted_changes):
                message += f". Some exceed {max_file_mb} MB. Increase --max-file-mb for large text files."
            raise ValueError(message)
        if not changed:
            raise ValueError("The selected revisions have no changes")
        diff = git(repo, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--unified=5",
                   base_sha, head_sha, "--")
        if len(diff) > MAX_DIFF_BYTES:
            raise ValueError("Diff exceeds 250 KB; split this case rather than truncate it.")
        if max(base_size, head_size) > SOURCE_WARNING_BYTES:
            print(f"Warning: source exceeds 30 MB (base {base_size / 1e6:.2f} MB, head {head_size / 1e6:.2f} MB). "
                  "Review workspaces may need more disk space and setup time.", file=sys.stderr)
        (tmp / "change.diff").write_bytes(diff)
        manifest = {"schema_version": 1, "id": name, "kind": kind, "mode": mode,
                    "prepared_at": now(), "base_sha": base_sha, "head_sha": head_sha,
                    "files": after, "before_files": before, "changed_files": changed,
                    "excluded_unchanged_files": sorted(skipped),
                    "diff_sha256": hashlib.sha256(diff).hexdigest(),
                    "snapshot_limits": {"max_source_mb": max_source_mb, "max_file_bytes": max_file_bytes},
                    "reference_status": "not_adjudicated"}
        manifest["fingerprint"] = digest({k: v for k, v in manifest.items() if k != "prepared_at"})
        write_json(tmp / "case.json", manifest)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp), target)
    return target


def check_case(path):
    manifest = json.loads((path / "case.json").read_text())
    for folder, key in [("source", "files"), ("before", "before_files")]:
        for name, metadata in manifest[key].items():
            candidate = path / folder / name
            if excluded(name) or candidate.is_symlink() or not candidate.is_file():
                raise ValueError("Case snapshot contains an invalid or missing file")
            if hashlib.sha256(candidate.read_bytes()).hexdigest() != metadata["sha256"]:
                raise ValueError("Case snapshot changed after preparation; prepare a new case")
        actual = {p.relative_to(path / folder).as_posix() for p in (path / folder).rglob("*") if p.is_file() or p.is_symlink()}
        if actual != set(manifest[key]):
            raise ValueError("Case contains additional files; prepare a new case")
    if hashlib.sha256((path / "change.diff").read_bytes()).hexdigest() != manifest["diff_sha256"]:
        raise ValueError("Case diff changed after preparation")
    expected = digest({k: v for k, v in manifest.items() if k not in {"prepared_at", "fingerprint"}})
    if expected != manifest["fingerprint"]:
        raise ValueError("Case metadata changed after preparation")
    return manifest
