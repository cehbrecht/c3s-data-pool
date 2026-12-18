"""Report indexed storage for configured pool roots without walking Lustre."""

import json
import subprocess
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path


def add_report_parser(commands):
    parser = commands.add_parser("report", help="Summarize pool sizes with limscaup-du")
    parser.add_argument("--config", type=Path, required=True, help="TOML with [report.pools]")
    parser.add_argument("--format", choices=("text", "json"), default="text")


def pool_roots(config):
    with config.open("rb") as stream:
        report = tomllib.load(stream).get("report")
    pools = report.get("pools") if isinstance(report, dict) else None
    if not isinstance(pools, dict) or not pools:
        raise ValueError("config requires a non-empty [report.pools] table")
    roots = {}
    for name, value in pools.items():
        if (
            not isinstance(value, str)
            or not value.startswith("/")
            or any(c in value for c in "*?[]\0")
        ):
            raise ValueError(f"{name}: expected an absolute directory without wildcards")
        path = Path(value)
        if path == path.parent or ".." in path.parts:
            raise ValueError(f"{name}: invalid pool root")
        root = str(path) + "/"
        if any(root.startswith(other) or other.startswith(root) for other in roots.values()):
            raise ValueError(f"{name}: overlapping pool roots would double count paths")
        roots[name] = root
    return roots


def read_summary(output, root):
    # The second table breaks down the same total by child. Only match the root.
    matches = []
    for line in output.splitlines():
        cells = [s.strip() for s in line.replace("│", "|").split("|")]
        if len(cells) == 7 and cells[1] == root:
            matches.append(cells)
    if len(matches) != 1:
        raise ValueError(f"{root}: expected one limscaup-du summary row")
    _, _, snapshot, size, _, count, _ = matches[0]
    if not size.isdecimal() or not count.isdecimal():
        raise ValueError(f"{root}: invalid size or path count")
    datetime.fromisoformat(snapshot)
    return dict(path=root, last_db_update=snapshot, sum_size=int(size), count_paths=int(count))


def query_pool(root):
    result = subprocess.run(["limscaup-du", root], capture_output=True, text=True)
    if result.returncode:
        reason = result.stderr.strip() or f"exit status {result.returncode}"
        raise ValueError(f"{root}: limscaup-du failed: {reason}")
    return read_summary(result.stdout, root)


def render_text(report):
    pools = report["pools"]
    width = max(5, *map(len, pools))
    lines = [f"{'Pool':<{width}}  {'TB':>10}  {'Paths':>12}  Last DB update"]
    for name, row in [*pools.items(), ("Total", report["total"])]:
        lines.append(
            f"{name:<{width}}  {row['sum_size'] / 1e12:10.2f}  {row['count_paths']:12,}"
            + (f"  {row['last_db_update']}" if "last_db_update" in row else "")
        )
    return "\n".join(lines)


def run_report(args):
    try:
        roots = pool_roots(args.config)
    except (OSError, ValueError) as exc:
        print(f"report: {exc}", file=sys.stderr)
        return 2
    try:
        pools = {name: query_pool(root) for name, root in roots.items()}
    except (OSError, ValueError) as exc:
        print(f"report: {exc}", file=sys.stderr)
        return 1
    total = {key: sum(row[key] for row in pools.values()) for key in ("sum_size", "count_paths")}
    report = dict(
        generated_at=datetime.now(UTC).isoformat(timespec="seconds"), pools=pools, total=total
    )
    print(json.dumps(report, indent=2) if args.format == "json" else render_text(report))
    return 0
