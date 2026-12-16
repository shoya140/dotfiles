#!/usr/bin/env python3
import argparse
import collections
import concurrent.futures
import datetime
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

KINDS = {
    "security": "セキュリティ",
    "bug": "不具合と信頼性",
    "performance": "性能",
    "refactoring": "リファクタリング",
    "test": "テスト",
    "dependency": "依存ライブラリ",
    "ci": "CI と配備",
    "docs": "文書のずれ",
}
PRIORITIES = ["高", "中", "低"]
ISSUE_VERDICTS = {
    "close": "クローズできる",
    "duplicate": "ほかの Issue にまとめられる",
    "decide": "判断が要る",
    "wait": "外の動きを待つ",
    "keep": "このまま残す",
}
PR_VERDICTS = {
    "merge": "マージに進める",
    "close": "閉じてよい",
    "fix": "直せば進む",
    "decide": "判断が要る",
    "wait": "外の動きを待つ",
}
LEFTOVER_VERDICTS = {
    "decide": "判断が要る",
    "resume": "再開できる",
    "wait": "外の動きを待つ",
    "delete": "片付けてよい",
}
DISMISSED = "対応しない"
AREA_LISTS = ("findings", "resolved", "issues", "prs", "leftovers", "gaps")
FACT_NAMES = {
    "settings": "GitHub の設定",
    "ci": "CI の実行記録",
    "issues": "Issue の一覧",
    "prs": "PR の一覧",
    "leftovers": "ブランチと作業の一覧",
    "code": "コードの集計",
}

REPORT = "local/PROJECT_REPORT.md"
NOTES_HEAD = "## 調査への指示"
NOTES_GUIDE = "<!-- この下は手で書く欄。次の回の調査に渡し、そのまま引き継ぐ -->"
GAPS_HEAD = "### 見られなかった所、浅かった所"
MARK = re.compile(r"<!-- project-report next=(\d+) surveyed=(\S+) -->")
ITEM = re.compile(r"^#{2,6}\s*(P-\d{3,})\b\s*(?:\[(高|中|低)\])?\s*(.*)$")

LONG_LIVED = re.compile(r"^(main|master|dev|develop|development|staging|stg|production|prod|gh-pages|release([/-].*)?)$")
GENERATED = re.compile(
    r"(^|/)(gen|generated|build|dist|vendor|third_party|node_modules)/"
    r"|\.(g|freezed|gr|pb|pbenum|pbjson|pbgrpc)\.dart$|\.pb\.go$|_pb\.(ts|js|py)$|\.min\.(js|css)$"
    r"|(^|/)(pnpm-lock\.yaml|yarn\.lock|package-lock\.json|pubspec\.lock|Podfile\.lock|go\.sum|uv\.lock|Cargo\.lock)$"
)
CODE_SUFFIXES = set(
    ".c .cc .cpp .css .dart .ex .go .gradle .h .html .java .js .jsx .kt .kts .m .mjs .mm .php .prisma .proto .py .rb"
    " .rs .scss .sh .sql .svelte .swift .tf .toml .ts .tsx .vue .yaml .yml .zsh".split()
)
SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY|\bAKIA[0-9A-Z]{16}\b|\bAIza[0-9A-Za-z_-]{30,}|\bgh[pousr]_[0-9A-Za-z]{30,}"
    r"|\bsk-[A-Za-z0-9_-]{20,}|\bxox[abprs]-[0-9A-Za-z-]{10,}|\beyJ[\w-]{20,}\.[\w-]{20,}"
)
BOLD = re.compile(r"\*\*[^*\s](?:[^*]*[^*\s])?\*\*|(?<!\w)__[^_\s](?:[^_]*[^_\s])?__(?!\w)")


def die(message):
    sys.exit(f"エラー: {message}")


def sh(cmd, cwd=None, stdin=None, timeout=600):
    env = dict(
        os.environ,
        GIT_TERMINAL_PROMPT="0",
        GIT_OPTIONAL_LOCKS="0",
        GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=10",
        GH_PROMPT_DISABLED="1",
    )
    p = subprocess.run(
        [str(c) for c in cmd], cwd=cwd, env=env, input=stdin, capture_output=True, text=True, errors="replace", timeout=timeout
    )
    if p.returncode != 0:
        detail = (p.stderr or p.stdout).strip().splitlines()
        raise RuntimeError(detail[0] if detail else f"{cmd[0]} が {p.returncode} で終わった")
    return p.stdout


def gh_json(*args):
    return json.loads(sh(["gh", *args]))


def in_parallel(fn, items, workers=8):
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        return list(pool.map(fn, items))


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def squeeze(text):
    return re.sub(r"\s+", " ", text or "").strip()


def clip(text, limit):
    text = re.sub(r"<!--.*?-->", "", text or "", flags=re.S).replace("\r", "").strip()
    return text if len(text) <= limit else text[:limit] + f"\n(以下略。全体は {len(text)} 字)"


def login(user):
    return (user or {}).get("login") or "不明"


def main_root(path):
    common = Path(sh(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=path).strip())
    return common.parent if common.name == ".git" else Path(sh(["git", "rev-parse", "--show-toplevel"], cwd=path).strip())


def github_slug(root):
    try:
        url = sh(["git", "remote", "get-url", "origin"], cwd=root).strip()
    except RuntimeError:
        return None
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", url)
    return m.group(1) if m else None


def parse_report(path):
    result = {"next": 1, "surveyed": None, "items": {}, "notes": "", "gaps": [], "usage": None}
    if not path.exists():
        return result
    body, _, notes = path.read_text(encoding="utf-8").partition("\n" + NOTES_HEAD)
    result["notes"] = notes.replace(NOTES_GUIDE, "").strip()
    mark = MARK.search(body)
    if mark:
        result["next"], result["surveyed"] = int(mark.group(1)), mark.group(2)
    used = re.search(r"^- (週の使用量.+)$", body, flags=re.M)
    result["usage"] = used.group(1) if used else None
    labels = {label: kind for kind, label in KINDS.items()}
    item, heading = None, ""
    for line in body.splitlines():
        m = ITEM.match(line)
        if m:
            item = {"id": m.group(1), "priority": m.group(2) or "中", "title": m.group(3).strip(), "kind": labels.get(heading), "lines": []}
            result["items"][item["id"]] = item
        elif line.startswith("#"):
            item, heading = None, line.lstrip("#").strip()
        elif item is not None:
            item["lines"].append(line)
        elif heading == GAPS_HEAD.lstrip("# ") and line.startswith("- ") and not line.startswith(("- なし", "- 取れなかったもの")):
            result["gaps"].append(line[2:].strip())
    for item in result["items"].values():
        text = "\n".join(item.pop("lines"))
        facts, _, decision = text.partition("- 判断:")
        item["text"], item["decision"] = facts.strip(), decision.strip()
        seen = re.search(r"初出: (\d{4}-\d{2}-\d{2})", facts)
        checked = re.search(r"最後に確かめた日: (\d{4}-\d{2}-\d{2})", facts)
        kind = re.search(r"^- 種類: (.+)$", facts, flags=re.M)
        item["first_seen"] = seen.group(1) if seen else None
        item["last_checked"] = checked.group(1) if checked else (result["surveyed"] or "")[:10] or None
        if kind:
            item["kind"] = labels.get(kind.group(1).strip())
        item["kind"] = item["kind"] or "bug"
    if result["items"]:
        result["next"] = max(result["next"], 1 + max(int(i[2:]) for i in result["items"]))
    return result


# ---- collect ----


def export_source(root, sha, dest):
    dest.mkdir()
    archive = subprocess.Popen(["git", "archive", sha], cwd=root, stdout=subprocess.PIPE)
    subprocess.run(["tar", "-x", "-C", str(dest)], stdin=archive.stdout, check=True)
    if archive.wait() != 0:
        raise RuntimeError("git archive に失敗した")


def live_refs(root, slug):
    source = ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"] if slug else []
    remote = f"https://github.com/{slug}.git" if slug else "origin"
    listing = sh(["git", *source, "ls-remote", "--heads", "--tags", remote], cwd=root)
    heads, tags = {}, {}
    for line in listing.splitlines():
        sha, ref = line.split("\t")
        if ref.startswith("refs/heads/"):
            heads[ref[11:]] = sha
        elif ref.startswith("refs/tags/"):
            tags[ref[10:].replace("^{}", "")] = sha
    sh(["git", *source, "fetch", "--no-tags", "--no-write-fetch-head", remote, "+refs/heads/*:refs/remotes/origin/*"], cwd=root)
    return heads, tags


def tracking_refs(root):
    out = sh(["git", "for-each-ref", "refs/remotes/origin", "--format=%(refname:lstrip=3)\t%(objectname)"], cwd=root)
    return {name: sha for name, sha in (line.split("\t") for line in out.splitlines()) if name != "HEAD"}


def describe_commits(root, shas):
    if not shas:
        return {}
    args = ["git", "log", "--no-walk=unsorted", "--ignore-missing", "--format=%H%x09%cs%x09%an%x09%s", "--stdin"]
    out = sh(args, cwd=root, stdin="\n".join(sorted(set(shas))) + "\n")
    return {sha: {"date": date, "author": author, "subject": subject} for sha, date, author, subject in (l.split("\t", 3) for l in out.splitlines())}


def count_commits(root, include, exclude):
    try:
        return int(sh(["git", "rev-list", "--count", "--ignore-missing", "--stdin"], cwd=root, stdin="\n".join([include, *(f"^{e}" for e in exclude)]) + "\n"))
    except RuntimeError:
        return None


def collect_code(root, sha, src, facts_dir):
    tracked = [p for p in sh(["git", "ls-tree", "-r", "-z", "--name-only", sha], cwd=root).split("\0") if p]
    generated = {p for p in tracked if GENERATED.search(p)}
    try:
        attrs = sh(["git", "check-attr", "--source", sha, "-z", "--stdin", "linguist-generated"], cwd=root, stdin="\0".join(tracked)).split("\0")
        generated |= {path for path, _, value in zip(attrs[0::3], attrs[1::3], attrs[2::3]) if value in ("true", "set")}
    except RuntimeError:
        pass
    lines, todos, parts = {}, [], collections.defaultdict(lambda: [0, 0])
    for path in tracked:
        if path in generated or Path(path).suffix not in CODE_SUFFIXES:
            continue
        file = src / path
        if file.is_symlink() or not file.is_file():
            continue
        text = file.read_text(encoding="utf-8", errors="replace").splitlines()
        lines[path] = len(text)
        part = parts[path.split("/")[0] if "/" in path else "(直下)"]
        part[0] += 1
        part[1] += len(text)
        todos += [f"{path}:{n} {squeeze(l)[:160]}" for n, l in enumerate(text, 1) if re.search(r"\b(TODO|FIXME|HACK|XXX)\b", l)]
    log = sh(["git", "log", "--since=90.days", "--no-merges", "--name-only", "--format=", sha], cwd=root)
    churn = collections.Counter(p for p in log.splitlines() if p in lines)
    out = ["# コードの概況 (生成物と lock ファイルを除く)", "", "## 大きいファイル", ""]
    out += [f"- {n} 行 {p}" for p, n in sorted(lines.items(), key=lambda x: -x[1])[:40]]
    out += ["", "## 直近 90 日によく変わったファイル (コミット数、行数)", ""]
    out += [f"- {c} 回 {lines[p]} 行 {p}" for p, c in churn.most_common(40)]
    out += ["", f"## TODO と FIXME ({len(todos)} 件)", ""]
    out += [f"- {t}" for t in todos[:200]]
    if len(todos) > 200:
        out.append(f"- (ほか {len(todos) - 200} 件は略)")
    (facts_dir / "code.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    return {name: {"files": f, "lines": n} for name, (f, n) in sorted(parts.items(), key=lambda x: -x[1][1])}, set(tracked)


def collect_settings(slug, branch, facts_dir):
    def get(endpoint):
        try:
            return endpoint, json.loads(sh(["gh", "api", f"repos/{slug}/{endpoint}"]))
        except (RuntimeError, ValueError) as e:
            return endpoint, {"error": str(e)}

    endpoints = [
        "rulesets",
        "environments",
        "actions/permissions",
        "actions/permissions/workflow",
        f"branches/{branch}/protection",
        "dependabot/alerts?state=open&per_page=100",
        "code-scanning/alerts?state=open&per_page=100",
        "secret-scanning/alerts?state=open&per_page=100&hide_secret=true",
    ]
    data = dict(in_parallel(get, endpoints))
    if isinstance(data["rulesets"], list):
        data["rulesets"] = [get(f"rulesets/{r['id']}")[1] for r in data["rulesets"]]
    write_json(facts_dir / "settings.json", data)
    return [f"{name.split('?')[0]}: {value['error'][:120]}" for name, value in data.items() if "/alerts" in name and "error" in value]


def collect_ci(slug, branch, facts_dir):
    runs = gh_json("run", "list", "-R", slug, "--branch", branch, "--limit", "200", "--json", "workflowName,conclusion,status,event,createdAt,url")
    groups = collections.defaultdict(list)
    for r in runs:
        groups[r["workflowName"]].append(r)
    out = [f"# {branch} の CI (直近 {len(runs)} 回の実行)", ""]
    for name, rs in sorted(groups.items()):
        failed = [r for r in rs if r["conclusion"] == "failure"]
        out.append(f"- {name}: {len(rs)} 回、失敗 {len(failed)} 回。最新は {rs[0]['createdAt'][:10]} {rs[0]['conclusion'] or rs[0]['status']} ({rs[0]['event']})")
        out += [f"  - 失敗 {r['createdAt'][:10]} {r['url']}" for r in failed[:5]]
    (facts_dir / "ci.md").write_text("\n".join(out) + "\n", encoding="utf-8")


def mentions_by_issue(prs):
    found = collections.defaultdict(list)
    for p in prs:
        text = f"{p['title']}\n{p['body'] or ''}\n{p['headRefName']}"
        for n in {int(x) for x in re.findall(r"(?:#|/issues/)(\d+)\b", text)} - {p["number"]}:
            found[n].append(p)
    return found


def pr_line(p):
    when = (p["mergedAt"] or p["closedAt"] or p["createdAt"])[:10]
    return f"#{p['number']} {p['state']} {when} → {p['baseRefName']}「{p['title']}」"


def collect_issues(issues, prs, facts_dir):
    mentions = mentions_by_issue(prs)
    issues = sorted(issues, key=lambda i: i["number"])
    files = max(1, math.ceil(len(issues) / 60)) if issues else 0
    size = math.ceil(len(issues) / files) if files else 0
    sets = {}
    for n in range(files):
        chunk, out = issues[n * size:(n + 1) * size], [f"# 開いている Issue ({n + 1}/{files})", ""]
        for i in chunk:
            comments = i["comments"]
            last = f"{comments[-1]['createdAt'][:10]} {login(comments[-1]['author'])}" if comments else "なし"
            out += [
                f"## #{i['number']} {i['title']}",
                f"- 作成 {i['createdAt'][:10]} {login(i['author'])}、最後のコメント {last}、担当 {'・'.join(login(a) for a in i['assignees']) or 'なし'}、"
                f"ラベル {'・'.join(l['name'] for l in i['labels']) or 'なし'}",
            ]
            closing = {p["number"] for p in i["closedByPullRequestsReferences"]}
            linked = sorted(mentions.get(i["number"], []), key=lambda p: p["number"])
            out += [f"- 触れている PR: {pr_line(p)}{' (この Issue を閉じる指定あり)' if p['number'] in closing else ''}" for p in linked[-12:]]
            out += ["", clip(i["body"], 4000) or "(本文なし)", ""]
            for c in comments[-8:]:
                out += [f"> {c['createdAt'][:10]} {login(c['author'])}: {squeeze(clip(c['body'], 1200))}", ""]
        sets[f"issues-{n + 1}"] = [i["number"] for i in chunk]
        (facts_dir / f"issues-{n + 1}.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    return sets


def collect_prs(root, slug, numbers, heads, branch, default, facts_dir):
    fields = (
        "number,title,author,isDraft,createdAt,baseRefName,headRefName,headRefOid,mergeable,mergeStateStatus,reviewDecision,"
        "latestReviews,statusCheckRollup,files,commits,body,comments,labels,additions,deletions"
    )

    def detail(number):
        for wait in (0, 4, 8):
            time.sleep(wait)
            d = gh_json("pr", "view", str(number), "-R", slug, "--json", fields)
            if d["mergeable"] != "UNKNOWN":
                break
        return d

    trees = {}

    def base_tree(base):
        if base not in trees:
            paths = set(sh(["git", "ls-tree", "-r", "-z", "--name-only", heads.get(base, default)], cwd=root).split("\0"))
            trees[base] = (paths, {p.split("/")[0] for p in paths})
        return trees[base]

    out = ["# 開いている PR", ""]
    for d in in_parallel(detail, sorted(numbers), 4):
        paths, tops = base_tree(d["baseRefName"])
        checks = collections.Counter((c.get("conclusion") or c.get("state") or c.get("status") or "?").lower() for c in d["statusCheckRollup"] or [])
        if d["baseRefName"] != branch:
            tops = tops & base_tree(branch)[1]
        gone = [f["path"] for f in d["files"] if f["path"].split("/")[0] not in tops or (f["deletions"] and f["path"] not in paths)]
        last = d["commits"][-1]["committedDate"][:10] if d["commits"] else "不明"
        out += [
            f"## #{d['number']} {d['title']}",
            f"- {login(d['author'])}、{'下書き、' if d['isDraft'] else ''}{d['headRefName']} → {d['baseRefName']}、作成 {d['createdAt'][:10]}、最後のコミット {last}",
            f"- マージの可否 {d['mergeable']} / {d['mergeStateStatus']}、レビュー {d['reviewDecision'] or 'なし'} "
            f"({'、'.join(login(r['author']) + ' ' + r['state'] for r in d['latestReviews']) or '記録なし'})、"
            f"チェック {'、'.join(f'{k} {v}' for k, v in checks.items()) or 'なし'}",
            f"- +{d['additions']} -{d['deletions']}、{len(d['files'])} ファイル。うち向き先か {branch} にもう無い場所のもの {len(gone)}",
        ]
        out += [f"  - {'(もう無い) ' if f['path'] in gone else ''}{f['path']} +{f['additions']} -{f['deletions']}" for f in d["files"][:40]]
        if len(d["files"]) > 40:
            out.append(f"  - (ほか {len(d['files']) - 40} ファイル)")
        out += ["", clip(d["body"], 2500) or "(本文なし)", ""]
        for r in d["latestReviews"]:
            if r.get("body"):
                out += [f"> レビュー {login(r['author'])} {r['state']}: {squeeze(clip(r['body'], 800))}", ""]
        for c in d["comments"][-8:]:
            out += [f"> {c['createdAt'][:10]} {login(c['author'])}: {squeeze(clip(c['body'], 800))}", ""]
    (facts_dir / "prs.md").write_text("\n".join(out) + "\n", encoding="utf-8")


def collect_leftovers(root, heads, tags, branch, default, prs, tracked, facts_dir):
    todo, works, spare = [], [], {"remote": [], "local": [], "worktree": []}
    by_head = collections.defaultdict(list)
    for p in prs:
        if not p["isCrossRepository"]:
            by_head[p["headRefName"]].append(p)
    bases = {p["baseRefName"]: p["number"] for p in prs if p["state"] == "OPEN"}
    local_out = sh(["git", "for-each-ref", "refs/heads", "--format=%(refname:lstrip=2)\t%(objectname)"], cwd=root)
    local = dict(line.split("\t") for line in local_out.splitlines())
    about = describe_commits(root, [*heads.values(), *local.values()])
    safe = set()
    live = sorted(set(heads.values()))

    def recent(sha, exclude):
        log = sh(["git", "log", "-4", "--format=%h %cs %an %s", "--ignore-missing", "--stdin"], cwd=root, stdin="\n".join([sha, *(f"^{e}" for e in exclude)]) + "\n")
        return [f"  - {line}" for line in log.splitlines()]

    def touched(sha):
        try:
            paths = [p for p in sh(["git", "diff", "--name-only", "-z", f"{default}...{sha}"], cwd=root).split("\0") if p]
        except RuntimeError:
            return f"{branch} と共通の祖先が無い"
        tops = collections.Counter(p.split("/")[0] for p in paths)
        return f"変更 {len(paths)} ファイル ({'、'.join(t for t, _ in tops.most_common(4))})、うち今の {branch} にあるもの {sum(p in tracked for p in paths)}"

    def pr_state(name, sha):
        known = sorted(by_head.get(name, []), key=lambda p: p["number"])
        merged = [p for p in known if p["state"] == "MERGED"]
        same = [p for p in merged if p["headRefOid"] == sha]
        if same:
            return "merged", f"PR #{same[-1]['number']} でマージ済み"
        if merged:
            return "extra", f"PR #{merged[-1]['number']} のマージの後に足されたコミットがある"
        if any(p["state"] == "OPEN" for p in known):
            return "open", f"PR #{known[-1]['number']} が開いている"
        if known:
            return "closed", f"PR #{known[-1]['number']} はマージせずに閉じられている"
        return "none", "PR なし"

    def remote_branch(entry):
        name, sha = entry
        if LONG_LIVED.match(name) or name == branch:
            return None
        ahead = count_commits(root, sha, [default])
        state, note = pr_state(name, sha)
        if state == "open":
            return None
        if name in bases:
            note = f"開いている PR #{bases[name]} の向き先。{note}"
        elif state == "merged" or ahead == 0:
            return f"{name} ({note if state == 'merged' else branch + ' にすべて入っている'})"
        info = about.get(sha, {})
        return {
            "name": f"リモートのブランチ {name}",
            "info": [f"- {info.get('date', '日付不明')} {info.get('author', '')}、{branch} に無いコミット {ahead}。{note}", f"- {touched(sha)}", *recent(sha, [default])],
        }

    def local_branch(entry):
        name, sha = entry
        if name == branch or LONG_LIVED.match(name):
            return None
        unpushed = count_commits(root, sha, live)
        state, note = pr_state(name, sha)
        if state == "merged" or unpushed == 0:
            safe.add(name)
            return f"{name} ({note if state == 'merged' else '同じコミットが GitHub にある'})"
        info = about.get(sha, {})
        return {
            "name": f"手元のブランチ {name}",
            "info": [f"- {info.get('date', '日付不明')}、GitHub に無いコミット {unpushed}。{note}", f"- {touched(sha)}", *recent(sha, live)],
        }

    for kind, fn, entries in (("remote", remote_branch, heads), ("local", local_branch, local)):
        for r in in_parallel(fn, sorted(entries.items())):
            if isinstance(r, str):
                spare[kind].append(r)
            elif r:
                todo.append(r)

    for block in sh(["git", "worktree", "list", "--porcelain"], cwd=root).strip().split("\n\n")[1:]:
        fields = dict((line.split(" ", 1) + [""])[:2] for line in block.splitlines())
        path = Path(fields["worktree"])
        shown = str(path.relative_to(root)) if root in path.parents else str(path)
        name = fields.get("branch", "").replace("refs/heads/", "") or "(ブランチなし)"
        if "prunable" in fields or not path.exists():
            spare["worktree"].append(f"{shown} (この Mac に実体なし。git worktree prune で消える)")
            continue
        try:
            dirty = len(sh(["git", "status", "--porcelain"], cwd=path, timeout=120).splitlines())
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            todo.append({"name": f"worktree {shown}", "info": [f"- {name}。状態を読めない: {e}"]})
            continue
        if not dirty and (name in safe or count_commits(root, fields["HEAD"], live) == 0):
            spare["worktree"].append(f"{shown} ({name}、変更なし)")
        else:
            todo.append({"name": f"worktree {shown}", "info": [f"- {name}、コミットしていない変更 {dirty} 件"]})

    for line in sh(["git", "stash", "list", "--format=%gd%x09%cs %gs"], cwd=root).splitlines():
        ref, text = line.split("\t", 1)
        todo.append({"name": f"stash {ref}", "info": [f"- {text}"]})
    status = sh(["git", "status", "--porcelain"], cwd=root, timeout=300).splitlines()
    if status:
        current = sh(["git", "branch", "--show-current"], cwd=root).strip() or "(ブランチなし)"
        todo.append({"name": "作業ツリーのコミットしていない変更", "info": [f"- 今のブランチは {current}", *(f"  - {s}" for s in status[:40])]})

    releases = []
    for name, sha in sorted(heads.items()):
        if LONG_LIVED.match(name) and name != branch:
            ahead, behind = count_commits(root, default, [sha]), count_commits(root, sha, [default])
            releases.append(f"- {branch} は {name} より {ahead} コミット先 ({name} だけにあるコミット {behind})")
            if ahead:
                works.append({"name": f"{name} に入っていない {branch} の変更", "info": [f"- {ahead} コミット", *recent(default, [sha])]})
    dates = describe_commits(root, tags.values())
    newest = sorted((t for t in tags.items() if t[1] in dates), key=lambda t: (dates[t[1]]["date"], t[0]), reverse=True)[:12]
    releases += [f"- タグ {name} ({dates[sha]['date']})。{branch} はこれより {count_commits(root, default, [sha])} コミット先" for name, sha in newest]

    for readme in sorted((root / "local").glob("*/*/README.md")):
        if readme.parts[-3] in ("secrets", "snapshots", "archive"):
            continue
        head = readme.read_text(encoding="utf-8", errors="replace")[:6000]
        state = re.search(r"^- 状態: (.+)$", head, flags=re.M)
        if state and re.search(r"保留|進行中|作成中|待ち|未着手|残り|残る|残って", state.group(1)):
            works.append({"name": str(readme.parent.relative_to(root)), "info": [f"- 状態: {state.group(1)}"]})

    out = ["# 宙に浮いている作業の候補", ""]
    for cover, label, entries in (("branches", "ブランチ、worktree、stash、作業ツリー", todo), ("works", "途中の作業とリリース待ち", works)):
        out += [f"## {cover}: {label} (判定が要るもの {len(entries)} 件)", ""]
        for t in entries:
            out += [f"### {t['name']}", *t["info"], ""]
    out += ["## リリースの状況", "", *(releases or ["- 記録なし"]), ""]
    out += ["## 機械的に片付けてよいと分かったもの (判定は不要)", ""]
    out += [f"- {label} {len(spare[k])}" for k, label in (("remote", "リモートのブランチ"), ("local", "手元のブランチ"), ("worktree", "worktree"))]
    (facts_dir / "leftovers.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    return {"branches": [t["name"] for t in todo], "works": [w["name"] for w in works]}, spare


def plan_usage():
    try:
        out = sh(["claude", "-p", "/usage", "--safe-mode", "--no-session-persistence"], timeout=60)
        return {name: {"used": int(used), "resets": resets} for name, used, resets in re.findall(r"^Current week \((.+?)\): (\d+)% used.*?resets (.+)$", out, flags=re.M)}
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        return {}


def collect(args):
    root = main_root(Path.cwd())
    run = Path(args.run).expanduser().resolve()
    if (run / "facts").exists():
        die("この置き場は収集済み。前の回の事実と混ざらないように、新しい場所を指定する")
    facts_dir = run / "facts"
    for name in ("facts", "out", "verify", "tmp"):
        (run / name).mkdir(parents=True)
    # Workflow は作業ディレクトリか scratchpad のスクリプトしか読めない
    shutil.copy(Path(__file__).resolve().with_name("survey.js"), run)
    now = datetime.datetime.now().astimezone()
    unavailable = []

    def attempt(label, fn, default):
        try:
            return fn()
        except (RuntimeError, ValueError, KeyError, OSError, subprocess.SubprocessError) as e:
            unavailable.append(f"{label}: {squeeze(str(e))[:200]}")
            return default

    slug = github_slug(root)
    if not slug:
        unavailable.append("GitHub: origin が GitHub ではないので、Issue と PR は調べていない")
    has_remote = bool(slug) or bool(attempt("リモート", lambda: sh(["git", "remote"], cwd=root).strip(), ""))
    heads, tags = attempt("リモートの取得 (最後に取得した内容で調べた)", lambda: live_refs(root, slug), (None, {})) if has_remote else ({}, {})
    if heads is None:
        heads = tracking_refs(root)
    branch = attempt("既定のブランチ", lambda: gh_json("repo", "view", slug, "--json", "defaultBranchRef")["defaultBranchRef"]["name"], None) if slug else None
    if not branch:
        branch = next((b for b in ("main", "master") if b in heads), None) or sh(["git", "branch", "--show-current"], cwd=root).strip()
    default = heads.get(branch) or sh(["git", "rev-parse", "HEAD"], cwd=root).strip()
    commit = describe_commits(root, [default])[default]

    src = run / "src"
    export_source(root, default, src)
    parts, tracked = collect_code(root, default, src, facts_dir)

    issues, prs = None, None
    if slug:
        issue_fields = "number,title,author,assignees,labels,createdAt,body,comments,closedByPullRequestsReferences"
        pr_fields = "number,title,body,state,createdAt,mergedAt,closedAt,headRefName,headRefOid,baseRefName,isCrossRepository"
        issues = attempt("Issue", lambda: gh_json("issue", "list", "-R", slug, "--state", "open", "--limit", "5000", "--json", issue_fields), None)
        prs = attempt("PR", lambda: gh_json("pr", "list", "-R", slug, "--state", "all", "--limit", "20000", "--json", pr_fields), None)
        attempt("CI の実行", lambda: collect_ci(slug, branch, facts_dir), None)
        unavailable += attempt("リポジトリの設定", lambda: collect_settings(slug, branch, facts_dir), [])
    sets = collect_issues(issues or [], prs or [], facts_dir)
    open_prs = [p for p in prs or [] if p["state"] == "OPEN"]
    if open_prs:
        sets["prs"] = sorted(p["number"] for p in open_prs)
        attempt("PR の詳細", lambda: collect_prs(root, slug, sets["prs"], heads, branch, default, facts_dir), None)
    nothing = ({"branches": [], "works": []}, {"remote": [], "local": [], "worktree": []})
    names, spare = attempt("ブランチと worktree", lambda: collect_leftovers(root, heads, tags, branch, default, prs or [], tracked, facts_dir), nothing)
    sets.update(names)

    report = root / REPORT
    previous = parse_report(report)
    write_json(facts_dir / "previous.json", previous)
    out = [f"# 前回の項目 ({previous['surveyed'] or 'なし'})", "", "前回の時点の記述。今も当てはまるかは、必ず今のコードで確かめる。", ""]
    for i in previous["items"].values():
        out += [f"## {i['id']} [{i['priority']}] {i['title']} ({KINDS[i['kind']]})", i["text"], f"- ユーザーの判断: {i['decision'] or 'なし'}", ""]
    (facts_dir / "previous.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    since = previous["surveyed"]
    merged_since = [p for p in prs or [] if since and p["mergedAt"] and datetime.datetime.fromisoformat(p["mergedAt"].replace("Z", "+00:00")) > datetime.datetime.fromisoformat(since)]

    usage = plan_usage()
    facts = {
        "usage": usage,
        "name": root.name,
        "root": str(root),
        "slug": slug,
        "branch": branch,
        "commit": default,
        "commit_date": commit["date"],
        "collected_at": now.isoformat(timespec="seconds"),
        "sets": sets,
        "titles": {str(x["number"]): x["title"] for x in [*(issues or []), *open_prs]},
        "spare": spare,
        "merged_since": [{"number": p["number"], "title": p["title"]} for p in sorted(merged_since, key=lambda p: p["number"])],
        "unavailable": unavailable,
        "fetched": {"issues": issues is not None, "prs": prs is not None},
    }
    write_json(facts_dir / "facts.json", facts)

    by_kind = collections.defaultdict(list)
    for i in previous["items"].values():
        by_kind[i["kind"]].append(i["id"])
    out = [
        f"# {root.name} ({slug or 'GitHub なし'})",
        "",
        f"- 調べるコード: {branch} {default[:9]} ({commit['date']}「{commit['subject']}」)。{src} に書き出した",
        f"- 収集した時刻: {now:%Y-%m-%d %H:%M}",
        *(f"- 週の使用量 ({name}): {u['used']}%。リセットは {u['resets']}" for name, u in usage.items()),
        *([f"- 前回の {previous['usage']}"] if previous["usage"] else []),
        f"- レポート: {REPORT} ({'書き換える' if report.exists() else '新しく作る'})",
        "",
        "## 判定が要るものの数 (covers の名前)",
        "",
        *(f"- {name}: {len(members)}" for name, members in sets.items()),
        "",
        "## コードの量 (生成物と lock ファイルを除く)",
        "",
        *(f"- {name}: {p['files']} ファイル {p['lines']} 行" for name, p in parts.items()),
        "",
        "## 前回の項目",
        "",
        *([f"- {KINDS[k]}: {'、'.join(ids)}" for k, ids in by_kind.items()] or ["- なし"]),
        "",
        "## 前回、見られなかった所や浅かった所",
        "",
        *([f"- {g}" for g in previous["gaps"]] or ["- なし"]),
        "",
        "## ユーザーからの調査への指示",
        "",
        previous["notes"] or "なし",
        "",
        "## 取れなかったもの",
        "",
        *([f"- {u}" for u in unavailable] or ["- なし"]),
    ]
    text = "\n".join(out) + "\n"
    (facts_dir / "summary.md").write_text(text, encoding="utf-8")
    print(text)


# ---- check ----


class Checker:
    def __init__(self, run):
        self.run = run
        self.facts = read_json(run / "facts" / "facts.json")
        self.previous = read_json(run / "facts" / "previous.json")
        self.errors = []
        self.notes = []

    def text(self, where, value, required=True, limit=700, quoted=False):
        if not isinstance(value, str) or not value.strip():
            if required:
                self.errors.append(f"{where}: 文が無い")
            return
        if len(value) > limit:
            self.errors.append(f"{where}: {len(value)} 字ある。{limit} 字までに縮める")
        if not quoted and BOLD.search(re.sub(r"`[^`]*`", "", value)):
            self.errors.append(f"{where}: 太字の記法を使わない")
        if SECRET.search(value):
            self.errors.append(f"{where}: 鍵らしい値が入っている。値を書かずに場所だけを示す")

    def evidence(self, where, entries):
        if not isinstance(entries, list) or not entries:
            self.errors.append(f"{where}: 根拠が無い")
            return
        if len(entries) > 5:
            self.errors.append(f"{where}: 根拠が {len(entries)} 個ある。決め手になるものを 5 個までに絞る")
        for n, e in enumerate(entries, 1):
            spot = f"{where} の根拠 {n}"
            path, quote = str(e.get("path") or ""), squeeze(e.get("quote"))
            path = path[2:] if path.startswith("./") else path
            if path.startswith("facts/"):
                base = self.run
            elif path.startswith("local/"):
                base = Path(self.facts["root"])
                if re.search(r"(^|/)(secrets|snapshots|state)/", path):
                    self.errors.append(f"{spot}: {path} は開かない決まりの場所")
                    continue
            else:
                base = self.run / "src"
            file = base / path
            if not path or ".." in Path(path).parts or not file.is_file():
                self.errors.append(f"{spot}: {path or '(path なし)'} は調べているコードに無い")
                continue
            if len(quote) < 6:
                self.errors.append(f"{spot}: quote に、その行の 6 字以上の抜き書きを入れる")
                continue
            self.text(spot, quote, limit=240, quoted=True)
            lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
            hits = [i for i, line in enumerate(lines, 1) if quote in squeeze(line)]
            if not hits:
                self.errors.append(f"{spot}: {path} に「{quote[:80]}」という行が無い")
                continue
            near = e.get("line") if isinstance(e.get("line"), int) else hits[0]
            e.update(path=path, quote=quote, line=min(hits, key=lambda i: abs(i - near)))

    def finding(self, where, f, partial=False):
        if not partial or "kind" in f:
            if f.get("kind") not in KINDS:
                self.errors.append(f"{where}: kind は {'、'.join(KINDS)} のどれか")
        if not partial or "priority" in f:
            if f.get("priority") not in PRIORITIES:
                self.errors.append(f"{where}: priority は 高、中、低 のどれか")
        for name, limit in (("title", 70), ("impact", 300), ("action", 350)):
            if not partial or name in f:
                self.text(f"{where} の {name}", f.get(name), limit=limit)
        if not partial or "evidence" in f:
            self.evidence(where, f.get("evidence"))
        for r in f.get("related") or []:
            self.text(f"{where} の related", r, limit=200)
        if f.get("id") and f["id"] not in self.previous["items"]:
            self.errors.append(f"{where}: {f['id']} は前回のレポートに無い。新しい項目なら id を書かない")

    def verdicts(self, label, entries, allowed, known):
        seen = set()
        for e in entries:
            number = e.get("number")
            where = f"{label} #{number}"
            if number not in known:
                self.errors.append(f"{where}: 開いている一覧に無い")
            if number in seen:
                self.errors.append(f"{where}: 2 回出てくる")
            seen.add(number)
            if e.get("verdict") not in allowed:
                self.errors.append(f"{where}: verdict は {'、'.join(allowed)} のどれか")
            if e.get("verdict") == "duplicate" and e.get("into") not in known:
                self.errors.append(f"{where}: まとめる先の番号を into に書く")
            self.text(where, e.get("reason"), limit=160)
            self.text(f"{where} の next", e.get("next"), required=False, limit=120)
        return seen

    def area(self, data, covers=(), previous=()):
        for name in AREA_LISTS:
            if not isinstance(data.setdefault(name, []), list):
                self.errors.append(f"{name}: 配列にする")
                data[name] = []
        for n, f in enumerate(data["findings"], 1):
            self.finding(f"findings {n}", f)
        for r in data["resolved"]:
            if r.get("id") not in self.previous["items"]:
                self.errors.append(f"resolved {r.get('id')}: 前回のレポートに無い")
            self.text(f"resolved {r.get('id')}", r.get("reason"), limit=300)
        sets = self.facts["sets"]
        all_issues = {n for name, members in sets.items() if name.startswith("issues-") for n in members}
        judged = self.verdicts("Issue", data["issues"], ISSUE_VERDICTS, all_issues)
        judged |= self.verdicts("PR", data["prs"], PR_VERDICTS, set(sets.get("prs", [])))
        for n, e in enumerate(data["leftovers"], 1):
            where = f"leftovers {n}"
            names = e.get("names")
            if not isinstance(names, list) or not names:
                self.errors.append(f"{where}: names に名前の配列を入れる")
                continue
            for name in names:
                if name in judged:
                    self.errors.append(f"{where}: {name} が 2 回出てくる")
                judged.add(name)
                if name not in sets["branches"] and name not in sets["works"]:
                    self.notes.append(f"{where}: 「{name}」は候補の一覧に無い。一覧のものなら見出しをそのまま写す。新しく見つけたものならこのままでよい")
            if e.get("verdict") not in LEFTOVER_VERDICTS:
                self.errors.append(f"{where}: verdict は {'、'.join(LEFTOVER_VERDICTS)} のどれか")
            self.text(where, e.get("reason"), limit=160)
            self.text(f"{where} の next", e.get("next"), required=False, limit=120)
            if len(names) > 1:
                self.text(f"{where} の label", e.get("label"), limit=80)
        for cover in covers:
            if cover not in sets:
                self.errors.append(f"covers の {cover} は無い。あるのは {'、'.join(sets)}")
                continue
            lacking = [m for m in sets[cover] if m not in judged]
            if lacking:
                self.errors.append(f"{cover}: 判定が無い: " + "、".join(f"#{m}" if isinstance(m, int) else str(m) for m in lacking))
        answered = {f.get("id") for f in data["findings"]} | {r.get("id") for r in data["resolved"]}
        lacking = [i for i in previous if i not in answered]
        if lacking:
            self.errors.append("前回の項目の答えが無い: " + "、".join(lacking))
        self.text("coverage", data.get("coverage"), limit=600)
        for g in data["gaps"]:
            self.text("gaps", g, limit=300)

    def verification(self, data, areas):
        needed = {}
        for key in areas:
            path = self.run / "out" / f"{key}.json"
            if not path.exists():
                self.errors.append(f"{path} が無い")
                continue
            needed.update(needs_verdict(key, read_area(path)))
        seen = set()
        for v in data.get("verdicts", []):
            ref, verdict = v.get("ref"), v.get("verdict")
            seen.add(ref)
            self.text(f"{ref} の reason", v.get("reason"), limit=400)
            if isinstance(ref, str) and re.match(r"^[\w-]+:\d+$", ref):
                if verdict not in ("confirmed", "adjusted", "refuted"):
                    self.errors.append(f"{ref}: verdict は confirmed、adjusted、refuted のどれか")
                changes = {k: v[k] for k in ("title", "priority", "impact", "action", "evidence") if k in v}
                if verdict == "adjusted":
                    if not changes:
                        self.errors.append(f"{ref}: adjusted なら、直した項目 (priority、title、impact、action、evidence) を入れる")
                    self.finding(ref, changes, partial=True)
            else:
                allowed = {"issue": ISSUE_VERDICTS, "pr": PR_VERDICTS, "leftover": LEFTOVER_VERDICTS}.get(needed.get(ref), {})
                if verdict not in ("confirmed", "adjusted"):
                    self.errors.append(f"{ref}: verdict は confirmed か adjusted")
                if verdict == "adjusted":
                    if v.get("to") not in allowed:
                        self.errors.append(f"{ref}: 直した後の判定を to に書く ({'、'.join(allowed)})")
                    self.text(f"{ref} の reason", v.get("reason"), limit=160)
                    self.text(f"{ref} の next", v.get("next"), required=False, limit=120)
        lacking = [r for r in needed if r not in seen]
        if lacking:
            self.errors.append("検証の答えが無い: " + "、".join(lacking))


def read_area(path):
    data = read_json(path)
    for name in AREA_LISTS:
        if not isinstance(data.get(name), list):
            data[name] = []
    return data


def assign_refs(key, data):
    for entries, prefix in ((data["findings"], f"{key}:"), (data["leftovers"], f"{key}:L")):
        pattern = re.compile(re.escape(prefix) + r"(\d+)$")
        used = {int(m.group(1)) for m in (pattern.match(str(e.get("ref"))) for e in entries) if m}
        number = max(used, default=0)
        for e in entries:
            if not pattern.match(str(e.get("ref"))):
                number += 1
                e["ref"] = f"{prefix}{number}"


def needs_verdict(key, data):
    assign_refs(key, data)
    refs = {f["ref"]: "finding" for f in data["findings"] if f.get("priority") != "低"}
    refs.update({f"#{i['number']}": "issue" for i in data["issues"] if i["verdict"] in ("close", "duplicate")})
    refs.update({f"#{p['number']}": "pr" for p in data["prs"] if p["verdict"] == "close"})
    refs.update({e["ref"]: "leftover" for e in data["leftovers"] if e["verdict"] == "delete"})
    return refs


def split_names(value):
    return [v for v in re.split(r"[,、\s]+", value or "") if v]


def check(args):
    path = Path(args.file).resolve()
    checker = Checker(path.parent.parent)
    try:
        data = read_json(path)
    except (OSError, ValueError) as e:
        die(f"{path} を読めない: {e}")
    if path.parent.name == "verify":
        checker.verification(data, split_names(args.covers))
    else:
        checker.area(data, split_names(args.covers), split_names(args.previous))
    for note in checker.notes:
        print(f"確認: {note}")
    if checker.errors:
        print("\n".join(f"直す: {e}" for e in checker.errors))
        sys.exit(1)
    if path.parent.name == "out":
        assign_refs(path.stem, data)
    write_json(path, data)
    print("OK")


# ---- merge ----


def merge(args):
    run = Path(args.run).expanduser().resolve()
    checker = Checker(run)
    facts, previous = checker.facts, checker.previous
    ids_path = run / "ids.json"
    ids = read_json(ids_path) if ids_path.exists() else {}
    verdicts = {}
    for path in sorted((run / "verify").glob("*.json")):
        for v in read_json(path)["verdicts"]:
            verdicts[v["ref"]] = v

    findings, refuted, resolved, coverage, gaps = [], [], {}, [], []
    issues, prs, leftovers, problems = {}, {}, [], []
    for path in sorted((run / "out").glob("*.json")):
        key, data = path.stem, read_json(path)
        checker.errors = []
        checker.area(data)
        problems += [f"{key}: {e}" for e in checker.errors]
        coverage.append({"key": key, "text": data.get("coverage", "")})
        gaps += data["gaps"]
        resolved.update({r["id"]: r["reason"] for r in data["resolved"]})
        needed = needs_verdict(key, data)
        for f in data["findings"]:
            v = verdicts.get(f["ref"])
            if v and v["verdict"] == "refuted":
                refuted.append({"title": f["title"], "reason": v["reason"]})
                if f.get("id"):
                    resolved[f["id"]] = f"検証で誤りと分かった: {v['reason']}"
                continue
            if v and v["verdict"] == "adjusted":
                f.update({k: v[k] for k in ("title", "priority", "impact", "action", "evidence") if k in v})
            findings.append({**f, "verified": bool(v)})

        def settle(e, ref):
            v = verdicts.get(ref)
            if v and v["verdict"] == "adjusted":
                e = {**e, "verdict": v["to"], "reason": v["reason"], "next": v.get("next", "")}
            return {**e, "verified": ref not in needed or bool(v)}

        for entries, store in ((data["issues"], issues), (data["prs"], prs)):
            for e in entries:
                if e["number"] in store:
                    problems.append(f"#{e['number']}: 2 つの担当が判定している ({store[e['number']]['verdict']} と {e['verdict']})")
                store[e["number"]] = settle(e, f"#{e['number']}")
        leftovers += [settle(e, e["ref"]) for e in data["leftovers"]]

    lead_path = run / "lead.json"
    lead = read_json(lead_path) if lead_path.exists() else {}
    number = previous["next"] + sum(1 for i in ids.values() if int(i[2:]) >= previous["next"])
    order = {k: n for n, k in enumerate(KINDS)}
    findings.sort(key=lambda f: (PRIORITIES.index(f["priority"]), order[f["kind"]], f["ref"]))
    for f in findings:
        if f["ref"] not in ids:
            if f.get("id"):
                ids[f["ref"]] = f["id"]
            else:
                ids[f["ref"]] = f"P-{number:03d}"
                number += 1
        f["id"] = ids[f["ref"]]
        old = previous["items"].get(f["id"])
        f["new"], f["first_seen"] = old is None, (old or {}).get("first_seen") or facts["collected_at"][:10]
    write_json(ids_path, ids)

    into = {m["from"]: m["into"] for m in lead.get("merge", [])}
    alive = {f["id"] for f in findings}
    for a, b in into.items():
        if a not in alive or b not in alive or b in into:
            problems.append(f"lead.json の merge: {a} を {b} にまとめられない")
        elif a in previous["items"]:
            resolved[a] = f"{b} にまとめた"
    findings = [f for f in findings if f["id"] not in into]
    counts = collections.Counter(f["id"] for f in findings)
    problems += [f"{i}: {n} つの担当が同じ番号で答えている。1 つに直す" for i, n in counts.items() if n > 1]
    current = set(counts)
    resolved = {i: r for i, r in resolved.items() if i not in current}
    unchecked = [i for i in previous["items"] if i not in current and i not in resolved]
    all_issues = [n for name, members in facts["sets"].items() if name.startswith("issues-") for n in members]
    judged = [name for e in leftovers for name in e["names"]]
    problems += [f"{name}: 2 回判定している" for name, n in collections.Counter(judged).items() if n > 1]
    missing = {
        "Issue": [n for n in all_issues if n not in issues],
        "PR": [n for n in facts["sets"].get("prs", []) if n not in prs],
        "宙に浮いている作業": [n for n in [*facts["sets"]["branches"], *facts["sets"]["works"]] if n not in judged],
    }
    write_json(
        run / "merged.json",
        {
            "findings": findings,
            "refuted": refuted,
            "resolved": resolved,
            "unchecked": unchecked,
            "issues": list(issues.values()),
            "prs": list(prs.values()),
            "leftovers": leftovers,
            "missing": missing,
            "coverage": coverage,
            "gaps": gaps,
            "next": max([previous["next"], *(1 + int(i[2:]) for i in ids.values())]),
        },
    )

    print(f"指摘 {len(findings)} 件 (新しい {sum(f['new'] for f in findings)}、検証なし {sum(not f['verified'] for f in findings)})、検証で落とした {len(refuted)} 件\n")
    for f in findings:
        e = f["evidence"][0]
        print(f"{f['id']} [{f['priority']}] {KINDS[f['kind']]}: {f['title']} ({e['path']}:{e['line']}){'' if f['new'] else ' 続き'}")
    print()
    for label, entries, names in (("Issue", issues.values(), ISSUE_VERDICTS), ("PR", prs.values(), PR_VERDICTS), ("宙に浮いている作業", leftovers, LEFTOVER_VERDICTS)):
        tally = collections.Counter()
        for e in entries:
            tally[e["verdict"]] += len(e.get("names", [1]))
        print(f"{label}: " + ("、".join(f"{names[v]} {tally[v]}" for v in names if tally[v]) or "判定なし"))
    print(f"解消した前回の項目: {'、'.join(resolved) or 'なし'}")
    near = []
    for n, a in enumerate(findings):
        for b in findings[n + 1:]:
            if any(x["path"] == y["path"] and abs(x["line"] - y["line"]) <= 3 for x in a["evidence"] for y in b["evidence"]):
                near.append(f"{a['id']} と {b['id']}")
    todo = [
        *(f"{label} の判定が無い: {'、'.join(str(m) for m in members)}" for label, members in missing.items() if members),
        *([f"前回の項目の答えが無い: {'、'.join(unchecked)}"] if unchecked else []),
        *([f"重なっているかもしれない (同じ場所を根拠にしている): {'、'.join(near)}"] if near else []),
        *problems,
    ]
    print("\n見直すもの:\n" + ("\n".join(f"- {t}" for t in todo) or "- なし"))


# ---- write ----


def code(text):
    return f"`` {text} ``" if "`" in text else f"`{text}`"


def cell(text):
    return squeeze(text).replace("|", "\\|")


def table(head, rows):
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head), *("| " + " | ".join(r) + " |" for r in rows), ""]


def write(args):
    run = Path(args.run).expanduser().resolve()
    facts, merged = read_json(run / "facts" / "facts.json"), read_json(run / "merged.json")
    collected = read_json(run / "facts" / "previous.json")
    lead_path = run / "lead.json"
    if not lead_path.exists():
        die(f"{lead_path} に要点と次にやることを書いてから実行する")
    lead = read_json(lead_path)
    root, slug = Path(facts["root"]), facts["slug"]
    target = Path(args.out).resolve() if args.out else root / REPORT
    latest = parse_report(target)
    items = {**collected["items"], **latest["items"]}
    decision = {i: item["decision"] for i, item in items.items()}

    closed = []
    if slug:
        try:
            still = {
                "issue": {x["number"] for x in gh_json("issue", "list", "-R", slug, "--state", "open", "--limit", "5000", "--json", "number")},
                "pr": {x["number"] for x in gh_json("pr", "list", "-R", slug, "--state", "open", "--limit", "5000", "--json", "number")},
            }
            closed = [e["number"] for e in merged["issues"] if e["number"] not in still["issue"]]
            closed += [e["number"] for e in merged["prs"] if e["number"] not in still["pr"]]
        except (RuntimeError, ValueError):
            facts["unavailable"].append("書き出す直前の Issue と PR の状態")
    issues = [e for e in merged["issues"] if e["number"] not in closed]
    prs = [e for e in merged["prs"] if e["number"] not in closed]

    known = {f["id"]: f["title"] for f in merged["findings"]}
    known.update({f"#{e['number']}": facts["titles"][str(e["number"])] for e in [*issues, *prs]})
    known.update({name: name for e in merged["leftovers"] for name in e["names"]})
    errors = [f"next の {n.get('ref')} は、今回の項目にも、開いている Issue と PR にも無い" for n in lead.get("next", []) if n.get("ref") not in known]
    checker = Checker(run)
    for p in lead.get("points", []):
        checker.text("points", p, limit=300)
    for n in lead.get("next", []):
        checker.text(f"next の {n.get('ref')}", n.get("why"), limit=300)
    errors += checker.errors
    if not lead.get("points") or not lead.get("next"):
        errors.append("lead.json に points と next が要る")
    if errors:
        die("\n".join(errors))

    def link(number, kind="issues"):
        return f"[#{number}](https://github.com/{slug}/{kind}/{number})"

    def mark(text):
        return "" if text else " (未検証)"

    def place(e):
        if e["path"].startswith("facts/"):
            return f"{FACT_NAMES[Path(e['path']).stem.split('-')[0]]}の"
        return code(f"{e['path']}:{e['line']}")

    def item(f, brief=False):
        places = [f"{place(e)} {code(e['quote'])}" for e in f["evidence"]]
        out = [f"#### {f['id']} [{f['priority']}] {squeeze(f['title'])}", ""]
        out += [f"- 種類: {KINDS[f['kind']]}"] if brief else []
        out += [f"- 根拠: {places[0]}"] if len(places) == 1 else ["- 根拠:", *(f"  - {p}" for p in places)]
        out += [] if brief else [f"- 起きること: {squeeze(f['impact'])}", f"- 直し方: {squeeze(f['action'])}"]
        out += [f"- 関連: {'、'.join(squeeze(r) for r in f['related'])}"] if f.get("related") else []
        out += [f"- 初出: {f['first_seen']}{'' if f['verified'] or f['priority'] == '低' else '。別の担当による検証はしていない'}"]
        return [*out, f"- 判断: {decision.get(f['id'], '')}".rstrip(), ""]

    active = [f for f in merged["findings"] if not decision.get(f["id"], "").startswith(DISMISSED)]
    dismissed = [f for f in merged["findings"] if f not in active]
    tally = collections.Counter(f["priority"] for f in active)
    stamp = datetime.datetime.fromisoformat(facts["collected_at"])
    out = [
        f"# プロジェクトの状況 ({facts['name']})",
        "",
        "- 内容: コードの課題 (番号は P-001 の形)、Issue と PR の判定、宙に浮いている作業。`/project-report` を打つたびに調べ直して、全体を書き換える",
        f"- 日付: {stamp:%Y-%m-%d %H:%M} の時点。コードは {facts['branch']} {facts['commit'][:9]} ({facts['commit_date']})",
        "- 機密度: 中 (直していない脆弱性の説明を含む。鍵や個人の値は入れない)",
        "",
        f"<!-- project-report next={merged['next']} surveyed={facts['collected_at']} -->",
        "",
        f"手で書いてよいのは、各項目の「判断」と、末尾の「調査への指示」だけ。この 2 つは次の回に引き継ぐ。判断を「{DISMISSED}」で始めると、次の回から課題の一覧を外れて末尾にまとまる。",
        "",
        "## 要点",
        "",
        *(f"- {squeeze(p)}" for p in lead["points"]),
        "",
        "### 次にやるとよいこと",
        "",
    ]
    for n, e in enumerate(lead["next"], 1):
        ref = e["ref"]
        shown = link(int(ref[1:]), "issues") if ref.startswith("#") else ref
        out.append(f"{n}. {shown}{'' if known[ref] == ref else ' ' + squeeze(known[ref])}: {squeeze(e['why'])}")
    out += ["", "## 前回からの変化", ""]
    if collected["surveyed"]:
        new = [f["id"] for f in active if f["new"]]
        out += [f"前回は {collected['surveyed'][:10]}。", "", f"- 新しい項目 {len(new)} 件: {'、'.join(new) or 'なし'}"]
        out += [f"- 解消した項目 {len(merged['resolved'])} 件{'' if merged['resolved'] else ': なし'}"]
        out += [f"  - {i} {items[i]['title']}: {squeeze(r)}" for i, r in merged["resolved"].items()]
        out += [f"- この間にマージされた PR {len(facts['merged_since'])} 件: {'、'.join(link(p['number'], 'pull') for p in facts['merged_since']) or 'なし'}"]
    else:
        out.append("初回のため、比べる相手はない。")
    out += ["", f"## コードの課題 ({len(active)} 件。高 {tally['高']}、中 {tally['中']}、低 {tally['低']})", ""]
    for kind, label in KINDS.items():
        chosen = [f for f in active if f["kind"] == kind]
        if chosen:
            out += [f"### {label}", ""]
            for f in chosen:
                out += item(f)

    for label, entries, names, kind in (("Issue", issues, ISSUE_VERDICTS, "issues"), ("PR", prs, PR_VERDICTS, "pull")):
        if not facts["fetched"]["prs" if kind == "pull" else "issues"]:
            out += [f"## {label}", "", "今回は取れなかったので、見ていない。", ""]
            continue
        out += [f"## {label} ({len(entries)} 件)", ""]
        out += [] if entries else ["開いているものはない。" if not merged["missing"][label] else "判定できたものはない。", ""]
        for verdict, label in names.items():
            rows = []
            for e in sorted((e for e in entries if e["verdict"] == verdict), key=lambda e: e["number"]):
                reason = cell(e["reason"]).rstrip("。") + (f"。#{e['into']} へ" if e.get("into") and verdict == "duplicate" else "") + mark(e["verified"])
                rows.append([link(e["number"], kind), cell(facts["titles"][str(e["number"])]), reason, *([cell(e.get("next") or "")] if kind == "pull" else [])])
            if rows:
                out += [f"### {label} ({len(rows)} 件)", "", *table(["番号", "題名", "理由", *(["次の一手"] if kind == "pull" else [])], rows)]

    out += ["## 宙に浮いている作業", ""]
    for verdict, label in LEFTOVER_VERDICTS.items():
        chosen = [e for e in merged["leftovers"] if e["verdict"] == verdict]
        if chosen:
            rows = [
                [cell(e["names"][0] if len(e["names"]) == 1 else f"{e['label']} ({len(e['names'])} 件)"), cell(e["reason"]) + mark(e["verified"]), cell(e.get("next") or "")]
                for e in chosen
            ]
            out += [f"### {label} ({sum(len(e['names']) for e in chosen)} 件)", "", *table(["もの", "理由", "次の一手"], rows)]
            for e in chosen:
                if len(e["names"]) > 1:
                    out += [f"{squeeze(e['label'])}:", "", "```", *e["names"], "```", ""]
    spare = facts["spare"]
    if any(spare.values()):
        out += ["### 中身が残らず入っていて、消してよいもの", "", "括弧の中の根拠を、収集のスクリプトで確かめたもの。worktree の中の、git が無視するファイル (.env など) は見ていない。実体のない worktree は、ほかの Mac で使っていないかを見てから消す。", ""]
        for key, label in (("remote", "リモートのブランチ"), ("local", "手元のブランチ"), ("worktree", "worktree")):
            if spare[key]:
                out += [f"{label} {len(spare[key])} 件", "", "```", *spare[key], "```", ""]

    if dismissed:
        out += ["## 対応しないと決めたもの", "", "今も当てはまることは、今回確かめた。", ""]
        for f in dismissed:
            out += item(f, brief=True)
    if merged["unchecked"]:
        out += ["## 今回確かめられなかった前回の項目", "", "今も当てはまるかは分からない。次の回で確かめる。", ""]
        for i in merged["unchecked"]:
            old = items[i]
            out += [
                f"#### {i} [{old['priority']}] {old['title']}",
                "",
                f"- 種類: {KINDS[old['kind']]}",
                f"- 最後に確かめた日: {old['last_checked'] or '不明'}",
                f"- 初出: {old['first_seen'] or '不明'}",
                f"- 判断: {decision.get(i, '')}".rstrip(),
                "",
            ]

    out += ["## 調べた範囲", "", *(f"- {c['key']}: {squeeze(c['text'])}" for c in merged["coverage"])]
    out += [f"- 検証で誤りと分かって落とした指摘 {len(merged['refuted'])} 件"]
    after = plan_usage()
    if after and facts["usage"]:
        workers = len(list((run / "out").glob("*.json"))) + len(list((run / "verify").glob("*.json")))
        change = "、".join(f"{name} {u['used']}% → {after[name]['used']}%" for name, u in facts["usage"].items() if name in after)
        out += [f"- 週の使用量の前と後 (担当 {workers} 人): {change}"]
    out += [f"- 調査の間に閉じられて外した番号: {'、'.join(f'#{n}' for n in closed)}"] if closed else []
    lacking = [f"{label} の判定ができなかった: {'、'.join(f'#{m}' if isinstance(m, int) else m for m in members)}" for label, members in merged["missing"].items() if members]
    gaps = [*(squeeze(g) for g in merged["gaps"]), *lacking, *(f"取れなかったもの: {u}" for u in facts["unavailable"])]
    out += ["", GAPS_HEAD, "", *(f"- {g}" for g in gaps or ["なし"]), ""]
    out += [NOTES_HEAD, "", NOTES_GUIDE, "", latest["notes"] or collected["notes"]]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).rstrip() + "\n"

    target.parent.mkdir(parents=True, exist_ok=True)
    draft = target.with_name(target.name + ".new")
    draft.write_text(text, encoding="utf-8")
    os.replace(draft, target)
    print(f"{target} を書き換えた ({len(text.splitlines())} 行)。課題 {len(active)}、Issue {len(issues)}、PR {len(prs)}、宙に浮いている作業 {sum(len(e['names']) for e in merged['leftovers'])}")


def main():
    parser = argparse.ArgumentParser(description="project-report スキルの道具")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, fn in (("collect", collect), ("merge", merge), ("write", write)):
        p = sub.add_parser(name)
        p.add_argument("run")
        p.set_defaults(fn=fn)
        if name == "write":
            p.add_argument("--out", help="試すときの書き出し先")
    p = sub.add_parser("check")
    p.add_argument("file")
    p.add_argument("--covers", default="")
    p.add_argument("--previous", default="")
    p.set_defaults(fn=check)
    args = parser.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
