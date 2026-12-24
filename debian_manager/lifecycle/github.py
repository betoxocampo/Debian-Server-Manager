"""Read the official, reviewed main tree over authenticated GitHub HTTPS."""
import hashlib
import io
import json
import re
import tarfile

from .releases import MAX_BYTES, REQUIRED, fetch, number, permitted, source_version

REPO = "betoxocampo/Debian-Server-Manager"
REPO_ID = 1503450845
WORKFLOW = 461006980
BOT = 199175422
API = f"https://api.github.com/repos/{REPO}"
WORKFLOW_HASH = "4841041205669061d979e2d9efd7671f7ec0417d1c4d49bc70c4ebb91ca21e26"


def require(ok):
    if not ok:
        raise ValueError("GitHub update verification failed")


def api(path):
    return json.loads(fetch(API + path, 2**20))


def ci(sha, event):
    runs = api(f"/actions/workflows/{WORKFLOW}/runs?event={event}&head_sha={sha}&per_page=1")
    run = runs["workflow_runs"][0] if runs["workflow_runs"] else {}
    require(run.get("head_sha") == sha and run["workflow_id"] == WORKFLOW
            and run["event"] == event and run["path"] == ".github/workflows/ci.yml"
            and run["head_repository"]["id"] == REPO_ID and run["repository"]["id"] == REPO_ID
            and run["status"] == "completed" and run["conclusion"] == "success")
    jobs = api(f"/actions/runs/{int(run['id'])}/attempts/{int(run['run_attempt'])}/jobs")["jobs"]
    require(any(job["name"] == "DSM checks" and job["conclusion"] == "success"
                and {"Check tracked files", "Run regression suite"} <= {
                    s["name"] for s in job["steps"] if s["conclusion"] == "success"} for job in jobs))


def reviewed(comments, head):
    for comment in reversed(comments):
        if comment["user"]["id"] != BOT:
            continue
        match = re.search(r"<!-- codex-review-state:v1 (.+?) -->", comment["body"])
        if match:
            review = json.loads(match[1])["code_review"]
            return (review["commit_sha"] == head and review["status"] == "completed"
                    and review["has_any_findings"] is False and review["has_unresolved_findings"] is False)
    return False


def approved_main():
    branch = api("/branches/main")
    sha = branch["commit"]["sha"]
    require(branch["protected"] is True and re.fullmatch("[0-9a-f]{40}", sha))
    commit = api("/commits/" + sha)
    require(commit["sha"] == sha and commit["commit"]["verification"]["verified"] is True)
    pulls = api(f"/commits/{sha}/pulls")
    matches = [p for p in pulls if p["merged_at"] and p["merge_commit_sha"] == sha
               and p["base"]["ref"] == "main" and p["base"]["repo"]["id"] == REPO_ID
               and p["head"]["repo"]["id"] == REPO_ID]
    require(len(matches) == 1)
    pr = matches[0]
    head = pr["head"]["sha"]
    require(re.fullmatch("[0-9a-f]{40}", head))
    # A squash with conflict resolution must not introduce unreviewed bytes.
    require(api("/commits/" + head)["commit"]["tree"]["sha"] == commit["commit"]["tree"]["sha"])
    comments = api(f"/issues/{int(pr['number'])}/comments?per_page=100")
    require(len(comments) < 100 and reviewed(comments, head))
    ci(head, "pull_request")
    ci(sha, "push")
    raw = f"https://raw.githubusercontent.com/{REPO}/{sha}/"
    require(hashlib.sha256(fetch(raw + ".github/workflows/ci.yml", 65536)).hexdigest() == WORKFLOW_HASH)
    return sha


def extract(data, sha, manifest, target):
    require(isinstance(manifest, dict) and set(REQUIRED) <= manifest.keys() and len(manifest) <= 1000)
    seen = set()
    total = 0
    prefix = REPO.split("/")[1] + "-" + sha + "/"
    with tarfile.open(fileobj=io.BytesIO(data), mode="r|gz") as archive:
        for index, entry in enumerate(archive):
            total += entry.size
            require(index < 3000 and 0 <= entry.size and total <= MAX_BYTES)
            if entry.isdir():
                continue
            require(entry.isfile() and not entry.issparse() and entry.name.startswith(prefix))
            name = entry.name[len(prefix):]
            if not permitted(name):
                continue
            require(name in manifest and name not in seen)
            content = archive.extractfile(entry).read()
            require(len(content) == entry.size and hashlib.sha256(content).hexdigest() == manifest[name])
            path = target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as output:
                output.write(content)
            seen.add(name)
    require(seen == manifest.keys())


def latest_github(repository, directory, highest):
    require(repository == REPO)
    sha = approved_main()
    manifest = json.loads(fetch(f"https://raw.githubusercontent.com/{REPO}/{sha}/.github/runtime.json", 262144))
    data = fetch(f"https://codeload.github.com/{REPO}/tar.gz/{sha}", MAX_BYTES)
    target = directory / "source"
    extract(data, sha, manifest, target)
    version = source_version(target)
    if number(version) < number(highest):
        raise ValueError("downgrade refused")
    require(api("/branches/main")["commit"]["sha"] == sha)
    return version
