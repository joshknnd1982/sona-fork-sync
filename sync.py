#!/usr/bin/env python3
"""Keeps your copies of github.com/sona-linux up to date.

Forks new repositories, adds new branches, tags and releases, and moves
branches forward. It never force-pushes, and never deletes a branch, tag,
release or finished file.

    python3 sync.py            sync and write STATUS.md
    python3 sync.py --dry-run  only say what would change
"""
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse

ORG = "sona-linux"
ME = os.environ.get("SYNC_OWNER") or "joshknnd1982"
DRY = "--dry-run" in sys.argv
changes, notes, errors = [], [], []


def run(*cmd, data=None):
    return subprocess.run(cmd, input=data, capture_output=True)


def api(path, method="GET", body=None):
    cmd = ["gh", "api", "-X", method, path] + (["--input", "-"] if body is not None else [])
    for attempt in range(6):
        r = run(*cmd, data=None if body is None else json.dumps(body).encode())
        if not r.returncode:
            return json.loads(r.stdout) if r.stdout.strip() else None
        message = (r.stdout + r.stderr).decode("utf-8", "replace")[:300]
        if attempt < 5 and re.search("too quickly|rate limit", message, re.I):
            time.sleep(600)  # GitHub throttles forking and releases
            continue
        raise RuntimeError(message)


def pages(path):
    found = []
    for page in range(1, 30):
        batch = api(f"{path}?per_page=100&page={page}")
        found += batch
        if len(batch) < 100:
            break
    return found


def my_forks():
    query = """query($owner: String!, $endCursor: String) { user(login: $owner) {
      repositories(first: 100, after: $endCursor, isFork: true, ownerAffiliations: OWNER) {
        pageInfo { hasNextPage endCursor } nodes { name parent { nameWithOwner } } } } }"""
    r = run("gh", "api", "graphql", "--paginate", "-f", f"query={query}", "-f", f"owner={ME}",
            "--jq", '.data.user.repositories.nodes[] | [(.parent.nameWithOwner // ""), .name] | @tsv')
    if r.returncode:
        raise RuntimeError("could not list your forks: " + r.stderr.decode()[:300])
    forks = {}
    for line in r.stdout.decode().splitlines():
        parent, name = line.split("\t")
        if parent.startswith(ORG + "/"):
            forks[parent.split("/", 1)[1]] = name
    return forks


def refs(owner, repo):
    r = run("git", "ls-remote", "--heads", "--tags", f"https://github.com/{owner}/{repo}.git")
    if r.returncode:
        raise RuntimeError(f"could not read {owner}/{repo}")
    pairs = (line.split("\t") for line in r.stdout.decode().splitlines())
    return {ref: sha for sha, ref in pairs if not ref.endswith("^{}")}


def sync_refs(repo, fork, default):
    theirs, mine = refs(ORG, repo), refs(ME, fork)
    for ref, sha in theirs.items():
        if mine.get(ref) == sha:
            continue
        kind = "branch" if ref.startswith("refs/heads/") else "tag"
        short = ref.split("/", 2)[2]
        label = f"{repo}: {kind} {short}"
        try:
            if ref not in mine:
                if not DRY:
                    api(f"repos/{ME}/{fork}/git/refs", "POST", {"ref": ref, "sha": sha})
                changes.append(f"{label} added")
            elif kind == "tag":
                notes.append(f"{label} was moved upstream; yours was left as it is")
            else:
                if not DRY:
                    api(f"repos/{ME}/{fork}/git/{urllib.parse.quote(ref)}", "PATCH",
                        {"sha": sha, "force": False})
                changes.append(f"{label} moved forward")
        except RuntimeError as e:
            if "not a fast forward" in str(e).lower():
                (errors if short == default else notes).append(
                    f"{label} was rewritten upstream; yours was left as it is")
            else:
                errors.append(f"{label}: {e}")


def upload(repo, fork, release_id, asset):
    url = (f"https://uploads.github.com/repos/{ME}/{fork}/releases/{release_id}/assets"
           f"?name={urllib.parse.quote(asset['name'])}")
    if asset.get("label"):
        url += "&label=" + urllib.parse.quote(asset["label"])
    down = subprocess.Popen(["gh", "api", "-H", "Accept: application/octet-stream",
                             f"repos/{ORG}/{repo}/releases/assets/{asset['id']}"],
                            stdout=subprocess.PIPE)
    up = subprocess.Popen(["gh", "api", "-X", "POST", url,
                           "-H", f"Content-Type: {asset['content_type']}",
                           "-H", f"Content-Length: {asset['size']}", "--input", "-"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    digest, size = hashlib.sha256(), 0
    try:
        while chunk := down.stdout.read(1 << 20):
            digest.update(chunk)
            size += len(chunk)
            up.stdin.write(chunk)
        up.stdin.close()
    except OSError:
        down.kill()
    out = up.stdout.read()
    up.wait()
    down.wait()
    if up.returncode:
        raise RuntimeError(f"upload of {asset['name']} failed")
    got = "sha256:" + digest.hexdigest()
    if size != asset["size"] or (asset.get("digest") and got != asset["digest"]):
        api(f"repos/{ME}/{fork}/releases/assets/{json.loads(out)['id']}", "DELETE")
        raise RuntimeError(f"{asset['name']} arrived damaged; the bad copy was removed")


def sync_releases(repo, fork):
    theirs = [r for r in pages(f"repos/{ORG}/{repo}/releases") if not r["draft"]]
    if not theirs:
        return
    mine = {r["tag_name"]: r for r in pages(f"repos/{ME}/{fork}/releases")}
    added = False
    for release in sorted(theirs, key=lambda r: r["created_at"]):
        tag = release["tag_name"]
        copy = mine.get(tag)
        if not copy:
            added = True
            changes.append(f"{repo}: release {tag} added")
            if DRY:
                continue
            # Backticks stop copied release notes from notifying the people they name.
            body = re.sub(r"(?<![\w`/.])@([A-Za-z0-9][\w/-]*)", r"`@\1`", release["body"] or "")
            copy = mine[tag] = api(f"repos/{ME}/{fork}/releases", "POST", {
                "tag_name": tag, "name": release["name"] or "", "body": body,
                "prerelease": release["prerelease"], "make_latest": "false"})
        have = {a["name"]: a for a in copy["assets"]}
        for asset in release["assets"]:
            old = have.get(asset["name"])
            if old and old["state"] == "uploaded":
                if old.get("digest") != asset.get("digest") or old["size"] != asset["size"]:
                    notes.append(f"{repo}: {asset['name']} in release {tag} changed upstream; "
                                 "your copy was kept")
                continue
            if not DRY:
                if old:  # a half-finished upload of our own
                    api(f"repos/{ME}/{fork}/releases/assets/{old['id']}", "DELETE")
                upload(repo, fork, copy["id"], asset)
            changes.append(f"{repo}: file {asset['name']} copied into release {tag}")
    if added and not DRY:
        try:
            latest = api(f"repos/{ORG}/{repo}/releases/latest")["tag_name"]
            api(f"repos/{ME}/{fork}/releases/{mine[latest]['id']}", "PATCH", {"make_latest": "true"})
        except (RuntimeError, KeyError):
            pass


def main():
    if os.environ.get("GITHUB_ACTIONS") and not os.environ.get("GH_TOKEN"):
        errors.append("The SYNC_TOKEN secret is missing or empty. See README.md.")
        return
    try:
        sources = {r["name"]: r["default_branch"] for r in pages(f"users/{ORG}/repos")}
    except RuntimeError as e:
        sources = {}
        errors.append(f"Could not list {ORG}: {e}")
    if not sources:
        errors.append(f"{ORG} is gone, empty or unreachable. Your copies were not changed.")
        return
    forks = my_forks()
    for repo, default in sorted(sources.items()):
        try:
            if repo not in forks:
                changes.append(f"{repo}: new repository forked")
                if DRY:
                    continue
                forks[repo] = api(f"repos/{ORG}/{repo}/forks", "POST")["name"]
                for _ in range(30):  # GitHub fills a new fork in the background
                    time.sleep(10)
                    if run("git", "ls-remote", "--exit-code",
                           f"https://github.com/{ME}/{forks[repo]}.git", "HEAD").returncode == 0:
                        break
            sync_refs(repo, forks[repo], default)
            sync_releases(repo, forks[repo])
        except Exception as e:
            errors.append(f"{repo}: {e}")
    notes.append(f"checked {len(sources)} repositories")


try:
    main()
except Exception as e:
    errors.append(str(e))
now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
lines = [f"# Last sync: {now}", "", "Result: " + ("PROBLEMS, see below" if errors else "OK"), ""]
for title, items in (("Problems", errors), ("Changes", changes), ("Notes", notes)):
    lines += [f"## {title}", ""] + ([f"- {i}" for i in items] or ["- none"]) + [""]
text = "\n".join(lines)
print(text)
if not DRY:
    with open("STATUS.md", "w", encoding="utf-8") as f:
        f.write(text)
sys.exit(1 if errors else 0)
