#!/usr/bin/env python3
"""Pull stable QuantPilot releases on a dedicated Paper host. See docs/CD.md."""

import fcntl
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path("/opt/quantpilot")
COMPOSE = ROOT / "docker-compose.yml"
DB = ROOT / "data/investor.db"
STATE = Path("/var/lib/quantpilot-cd")
BLOCK = STATE / "review-required"
REPO = "Charles-0509/QuantPilot"
API = "https://api.github.com/repos/" + REPO
WORKFLOW = "release.yml"
NY = ZoneInfo("America/New_York")
PROBE = """
import asyncio, hashlib, json
from datetime import datetime, UTC
from app.config import get_settings
from app.services.runtime import build_alpaca
from app.services.engine import TradingEngine
from app.services import execution_scope as scope
settings = get_settings()
broker = build_alpaca(settings, 1)
assert broker.configured and broker.paper
clock = broker.get_clock()
opening = datetime.fromisoformat(str(clock['next_open']).replace('Z','+00:00'))
assert clock['is_open'] is False and (opening-datetime.now(UTC)).total_seconds()>5400
engine = TradingEngine(settings, broker, user_id=1)
positions = {row['symbol']:float(row['qty']) for row in broker.get_positions_fresh()}
orders = asyncio.run(engine._fresh_open_orders())
roles, owners, configured = engine._known_order_roles(orders)
ledger = engine._ledger_snapshot()
coverage = scope.protection_coverage(ledger,orders,roles,owners,configured,positions=positions)
assert all(row['status']=='protected' for row in coverage)
for symbol in {key[1] for key in ledger}:
    total = sum(qty for (_,ticker),qty in ledger.items() if ticker==symbol)
    assert abs(positions[symbol]-total)<1e-6
legs = []
for order in orders:
    if engine._order_is_terminal(order):
        continue
    assert scope.order_role(order,roles)==scope.ROLE_PROTECTIVE
    assert scope.order_status(order) in ('new','accepted','held')
    legs.append([str(order.get(key)) for key in ('id','symbol','side','qty','filled_qty','status','limit_price','stop_price')])
print(hashlib.sha256(json.dumps([positions,sorted(legs)],sort_keys=True).encode()).hexdigest())
"""


class Deferred(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def run(*args, timeout=90):
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    require(result.returncode == 0, f"{args[0]} {args[1]} failed ({result.returncode})")
    return result.stdout.strip()


def github(path):
    request = urllib.request.Request(API + path, headers={"User-Agent": "QuantPilot-CD"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.load(response)


def version(tag):
    if not re.fullmatch(r"v(?:0|[1-9]\d{0,5})(?:\.(?:0|[1-9]\d{0,5})){2}", tag, re.ASCII):
        raise ValueError("invalid stable version")
    return tuple(map(int, tag[1:].split(".")))


def find_candidate(current):
    releases = github("/releases?per_page=50")
    eligible = [
        item["tag_name"]
        for item in releases
        if item.get("published_at")
        and not item["draft"]
        and not item["prerelease"]
        and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", item["tag_name"])
    ]
    tag = max(eligible, key=version, default=current)
    if version(tag) <= version(current):
        return None
    ref = github("/git/ref/tags/" + tag)["object"]
    if ref["type"] == "tag":
        ref = github("/git/tags/" + ref["sha"])["object"]
    sha = ref["sha"]
    require(ref["type"] == "commit" and re.fullmatch("[a-f0-9]{40}", sha), "invalid tag target")
    runs = github(f"/actions/workflows/{WORKFLOW}/runs?event=push&head_sha={sha}")["workflow_runs"]
    matches = [
        row
        for row in runs
        if row["head_sha"] == sha
        and row["head_branch"] == tag
        and row["path"] == ".github/workflows/release.yml"
        and row["event"] == "push"
        and row["head_repository"]["full_name"].lower() == REPO.lower()
    ]
    if not matches or matches[0]["conclusion"] != "success":
        raise Deferred("Release workflow not successful")
    jobs = github(f"/actions/runs/{matches[0]['id']}/jobs?filter=all&per_page=100")["jobs"]
    latest = {}
    for job in sorted(jobs, key=lambda item: item["id"]):
        latest[job["name"]] = job["conclusion"]
    for name in [
        "Verify tag, versions, and tests",
        "Build and publish multi-arch GHCR image",
        "Publish GitHub Release",
    ]:
        require(latest.get(name) == "success", "release job missing or unsuccessful")
    require(
        github(f"/compare/{sha}...main")["status"] in ("ahead", "identical"), "tag is not on main"
    )
    return tag, sha


def window(now):
    local = now.astimezone(NY)
    return local.hour >= 21 or local.hour < 3


def probe():
    result = run("docker", "exec", "quantpilot", "python", "-B", "-c", PROBE)
    require(re.fullmatch("[0-9a-f]{64}", result), "unverified Paper snapshot")
    return result


def health():
    return json.loads(
        run(
            "docker",
            "exec",
            "quantpilot",
            "curl",
            "-fsS",
            "--max-time",
            "6",
            "http://127.0.0.1:10000/api/health",
        )
    )


def read_db(path):
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10))


def snapshot(path):
    with read_db(path) as db:
        db.execute("BEGIN")
        for table, clause in {
            "execution_incidents": "status='active'",
            "signals": "status like 'pending%' or status='created'",
            "risk_actions": "status='pending_reconciliation'",
            "auxiliary_intents": "status='pending_reconciliation'",
            "backtest_runs": "status in ('pending','running')",
            "research_studies": "status in ('training','preparing','evaluating')",
            "broker_settings": "trading_mode!='paper' or broker!='alpaca'",
            "strategy_positions": "user_id!=1 and abs(qty)>0.000001",
            "engine_state": "user_id!=1 and status='running'",
        }.items():
            if db.execute(f"select 1 from {table} where {clause} limit 1").fetchone():
                raise Deferred("unsafe state in " + table)
        return [
            db.execute("select " + query).fetchall()
            for query in (
                "user_id,status from engine_state order by user_id",
                "id,enabled,version,definition from strategies where is_template=0 order by id",
                "user_id,strategy_id,symbol,qty from strategy_positions order by id",
                "* from risk_settings order by id",
                "user_id,broker,trading_mode,revision from broker_settings order by user_id",
                "count(*),sum(filled_qty) from orders",
            )
        ]


def verify(path):
    with read_db(path) as db:
        require(db.execute("pragma quick_check").fetchall() == [("ok",)], "database integrity")
        require(not db.execute("pragma foreign_key_check").fetchone(), "foreign key failure")
        return db.execute("select version_num from alembic_version").fetchall()


def backup(folder):
    folder.mkdir(mode=0o700, parents=True)
    for source in (COMPOSE, ROOT / ".env", ROOT / "data/.credentials.key"):
        shutil.copyfile(source, folder / source.name)
    target = folder / "investor.db"
    with read_db(DB) as source, closing(sqlite3.connect(target)) as dest:
        source.backup(dest)
    verify(target)
    return target


def rehearsal(image, folder):
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        work = Path(temp)
        database = work / "investor.db"
        shutil.copyfile(folder / "investor.db", database)
        for path in (work, database):
            os.chown(path, 10001, 10001)
        run(
            "docker",
            "run",
            "--rm",
            "--network=none",
            "--cap-drop=ALL",
            "-v",
            temp + ":/app/data",
            image,
            "alembic",
            "upgrade",
            "head",
            timeout=180,
        )
        require(snapshot(database) == snapshot(folder / "investor.db"), "migration changed state")
        return verify(database)


def build(tag, sha):
    image = f"quantpilot:cd-{tag}-{sha[:12]}"
    with tempfile.TemporaryDirectory() as temp:
        run("git", "-C", temp, "init", "-q")
        run(
            "git",
            "-C",
            temp,
            "fetch",
            "--depth=1",
            "--no-tags",
            f"https://github.com/{REPO}.git",
            sha,
        )
        require(run("git", "-C", temp, "rev-parse", "FETCH_HEAD") == sha, "wrong source")
        run("git", "-C", temp, "checkout", "--detach", sha)
        run(
            "docker",
            "build",
            "-t",
            image,
            "--build-arg",
            "QUANTPILOT_RELEASE=" + tag,
            "--build-arg",
            "OCI_IMAGE_REVISION=" + sha,
            temp,
            timeout=900,
        )
    config = json.loads(run("docker", "image", "inspect", "--format", "{{json .Config}}", image))
    require(
        config["User"] == "quantpilot"
        and config["Labels"]["org.opencontainers.image.revision"] == sha,
        "image identity",
    )
    return image


def deploy(image, tag, before):
    text = COMPOSE.read_text()
    match = re.search(r"image:\s*(\S+)", text)
    if match is None:
        raise RuntimeError("compose image missing")
    COMPOSE.write_text(text[: match.start(1)] + image + text[match.end(1) :])
    try:
        run(
            "docker",
            "compose",
            "-f",
            str(COMPOSE),
            "up",
            "-d",
            "--no-deps",
            "--pull",
            "never",
            "quantpilot",
        )
        for _ in range(45):
            if (
                run("docker", "inspect", "--format", "{{.State.Health.Status}}", "quantpilot")
                == "healthy"
            ):
                break
            time.sleep(2)
        else:
            raise RuntimeError("health check timeout")
        health = json.loads(
            run("docker", "exec", "quantpilot", "curl", "-fsS", "http://127.0.0.1:10000/api/health")
        )
        if health.get("release") != tag or snapshot(DB) != before:
            raise RuntimeError("post-deploy identity or state check failed")
        (STATE / "last-release").write_text(tag + "\n")
    except Exception:
        COMPOSE.write_text(text)
        run(
            "docker",
            "compose",
            "-f",
            str(COMPOSE),
            "up",
            "-d",
            "--no-deps",
            "--pull",
            "never",
            "quantpilot",
        )
        raise


def main():
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(STATE / "runner.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        now = datetime.now(UTC).astimezone(NY)
        if now.weekday() < 5 and 9 <= now.hour < 16:
            return 0
        current = (
            (STATE / "last-release").read_text().strip()
            if (STATE / "last-release").exists()
            else "v0.0.0"
        )
        release = find_candidate(current)
        if release is None:
            return 0
        tag, sha = release
        before = snapshot(DB)
        backup_dir = STATE / f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{tag}"
        backup(backup_dir)
        image = build(tag, sha)
        rehearsal(image, backup_dir)
        deploy(image, tag, before)
        print(f"deployed {tag} {sha}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
