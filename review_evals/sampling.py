"""Small guided-pilot helpers. Reuse the existing runner and saved receipts."""
from pathlib import PurePosixPath

from .cases import excluded, git, MAX_DIFF_BYTES
from .common import digest


def routine_sample_path(name):
    """Skip obvious maintenance-only changes, without claiming semantic analysis."""
    path = PurePosixPath(name)
    dependency_files = {'go.mod', 'go.sum', 'package.json', 'package-lock.json',
        'yarn.lock', 'pnpm-lock.yaml', 'bun.lock', 'bun.lockb', 'uv.lock',
        'poetry.lock', 'Pipfile', 'Pipfile.lock', 'pyproject.toml', 'Cargo.toml',
        'Cargo.lock', 'Gemfile', 'Gemfile.lock', 'composer.json', 'composer.lock'}
    return (path.name in dependency_files or path.name.startswith('requirements')
            or path.suffix.lower() in {'.md', '.rst', '.txt', '.lock'}
            or any(p in {'docs', 'doc', 'generated', 'vendor', 'dist'} for p in path.parts)
            or path.name.endswith(('.min.js', '.min.css', '.pb.go')))


def samples(repo, limit=3, kind="pr", history_limit=200):
    """Suggest local historical changes; never infer bugs from commit messages."""
    if not 1 <= limit <= 10:
        raise ValueError("Choose between 1 and 10 samples")
    if type(history_limit) is not int or not 1 <= history_limit <= 2000:
        raise ValueError('History search must cover between 1 and 2000 commits')
    rows = git(repo, "log", "--first-parent", f"-{history_limit}", "--format=%H%x09%P%x09%s").decode().splitlines()
    choices, skipped, seen = [], [], set()
    for row in rows:
        head, parents, title = row.split("\t", 2)
        if not parents:
            continue
        base = parents.split()[0]
        names = [s for s in git(repo, "diff", "--name-only", "--no-renames", "-z", base, head).decode().split("\0") if s]
        if not names or any(excluded(n) for n in names):
            skipped.append({"head": head, "reason": "Empty change or excluded configuration/secret file changed"})
            continue
        if all(routine_sample_path(n) for n in names):
            skipped.append({'head': head, 'reason': 'Dependency/documentation/generated-only change; inspect explicitly if this is your target workload'})
            continue
        patch = git(repo, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--unified=5", base, head)
        if len(patch) > MAX_DIFF_BYTES or b"Binary files " in patch or b"GIT binary patch" in patch:
            skipped.append({"head": head, "reason": "Binary change or diff above 250 KB"})
            continue
        substantive = git(repo, 'diff', '--no-ext-diff', '--no-textconv', '--no-renames',
                          '--ignore-all-space', '--ignore-blank-lines', base, head)
        key = digest(patch.decode("utf-8", errors="replace"))
        if key in seen:
            continue
        seen.add(key)
        surface = any(any(term in n.lower() for term in ("auth", "session", "token", "upload", "request", "route", "permission", "security")) for n in names)
        choices.append({"id": "change-" + head[:10], "base": base, "head": head, "title": title,
                        "changed_files": names, "diff_bytes": len(patch),
                        "added_lines": sum(line.startswith(b'+') and not line.startswith(b'+++') for line in patch.splitlines()),
                        "deleted_lines": sum(line.startswith(b'-') and not line.startswith(b'---') for line in patch.splitlines()),
                        "needs_diff_review": True,
                        "whitespace_only_hint": not bool(substantive),
                        "reason": "Security-related path; inspect the change before selecting" if kind == "security" and surface else "Recent first-parent change; no verified bug label",
                        "security_path_hint": surface, "reference_status": "unverified"})
    # Whitespace can change behavior (e.g. Python indentation). Flag and
    # deprioritize these candidates, but leave semantic exclusion to the guide.
    choices.sort(key=lambda c: (c['whitespace_only_hint'],
                               not c['security_path_hint'] if kind == 'security' else False))
    # Prefer different changed-file sets instead of near-identical consecutive changes.
    selected, file_sets = [], set()
    for candidate in choices:
        signature = tuple(candidate["changed_files"])
        if signature not in file_sets:
            selected.append(candidate)
            file_sets.add(signature)
        if len(selected) == limit:
            break
    for candidate in choices:
        if len(selected) == limit:
            break
        if candidate not in selected:
            selected.append(candidate)
    return {"suggestions": selected, "skipped": skipped, "searched_commits": len(rows),
            "history_limit": history_limit,
            "note": "Discovery candidates, not an approved sample or verified bugs. Inspect each diff, callers/tests and expected behavior before inclusion; skip cosmetic/generated/trivial changes the path filter misses. Search PR discussions and linked fixes through repository access. Return fewer useful cases rather than padding. Include selection rationale and evidence status in the combined setup proposal. Titles and later fixes never enter reviewer inputs."}
