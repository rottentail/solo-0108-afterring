from . import receipts
from .coordinates import block_key, number, track_key
from .coverage import present
from .encoding import digest
from .errors import RequestError
from .samples import normalize
from .seals import boundary


FORMAT = "afterring-resupply/1"
MAX_BATCHES = 256
MAX_DEPENDENCIES = 64
STATUSES = ("confirmed", "ready", "waiting", "blocked", "redo")


def _item(item):
    if not isinstance(item, dict) or "batch" not in item or "blocks" not in item:
        raise RequestError(400, "invalid_plan", "补投清单每项须提供批号、块内容和可选的依赖前批")
    if set(item) - {"batch", "blocks", "depends_on"}:
        raise RequestError(400, "invalid_plan", "补投清单项只能包含批号、块内容和依赖前批")
    batch = receipts.batch_id(item["batch"])
    blocks = normalize(item["blocks"])
    raw = item.get("depends_on", [])
    if not isinstance(raw, list) or len(raw) > MAX_DEPENDENCIES:
        raise RequestError(400, "invalid_plan", "依赖前批须为至多 64 个批号的数组", batch=batch)
    depends_on = []
    for value in raw:
        dependency = receipts.batch_id(value)
        if dependency in depends_on:
            raise RequestError(400, "duplicate_dependency", "同一项不能重复依赖同一批",
                               batch=batch, dependency=dependency)
        depends_on.append(dependency)
    return {"batch": batch, "blocks": blocks, "depends_on": depends_on, "digest": digest(blocks)}


def _manifest(data):
    if not isinstance(data, dict) or set(data) - {"ticket", "expected_seq", "batches"}:
        raise RequestError(400, "invalid_plan", "补投请求只能包含观察票、预期修订和批次清单")
    expected_seq = None
    if "expected_seq" in data:
        expected_seq = number(data["expected_seq"], "预期修订", 1, 2**63 - 1)
    raw = data.get("batches")
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_BATCHES:
        raise RequestError(400, "plan_size", "补投清单须有 1 至 256 个批次")
    groups = {}
    for raw_item in raw:
        entry = _item(raw_item)
        groups.setdefault(entry["batch"], []).append(entry)
    entries = []
    collisions = {}
    for batch, group in groups.items():
        digests = sorted({entry["digest"] for entry in group})
        if len(digests) > 1:
            collisions[batch] = digests
        entries.append(group[0])
    return entries, collisions, expected_seq


def _cycles(entries):
    """Map every batch sitting on a dependency cycle to its sorted strongly connected component."""
    names = {entry["batch"] for entry in entries}
    graph = {entry["batch"]: [name for name in entry["depends_on"] if name in names] for entry in entries}
    order = {}
    low = {}
    stack = []
    on_stack = set()
    components = []

    def strong(node):
        order[node] = low[node] = len(order)
        stack.append(node)
        on_stack.add(node)
        for nxt in graph[node]:
            if nxt not in order:
                strong(nxt)
                low[node] = min(low[node], low[nxt])
            elif nxt in on_stack:
                low[node] = min(low[node], order[nxt])
        if low[node] == order[node]:
            component = []
            while True:
                member = stack.pop()
                on_stack.discard(member)
                component.append(member)
                if member == node:
                    break
            components.append(component)

    for entry in entries:
        if entry["batch"] not in order:
            strong(entry["batch"])
    cycles = {}
    for component in components:
        if len(component) > 1 or (component and component[0] in graph[component[0]]):
            members = sorted(component)
            for member in members:
                cycles[member] = members
    return cycles


def _receipt_citation(batch, receipt, **facts):
    return {"source": "receipt", "batch": batch, "seq": receipt["seq"],
            "digest": receipt["digest"], "blocks": receipt["blocks"], **facts}


def _current(view, block):
    row = view.row(block_key(block["track"], block["index"]))
    return row.seq if present(row) else 0


def _replay_issue(view, block, expected):
    """Why a block cannot go out as committed: position, sealing or a stale revision."""
    name, index = block["track"], block["index"]
    geometry = view.row(track_key(name))
    if geometry is None:
        return {"source": "block", "track": name, "index": index, "reason": "unknown_track"}
    if block["samples"] is not None and len(block["samples"]) != geometry.value["width"]:
        return {"source": "block", "track": name, "index": index, "reason": "width_mismatch",
                "expected_width": geometry.value["width"], "actual_width": len(block["samples"])}
    sealed_to = boundary(view.row, name)
    if index < sealed_to:
        return {"source": "block", "track": name, "index": index, "reason": "sealed",
                "sealed_to": sealed_to}
    if expected != block["expected"]:
        return {"source": "block", "track": name, "index": index, "reason": "revision_changed",
                "expected": block["expected"], "actual": expected}
    if block["samples"] is None and expected == 0:
        return {"source": "block", "track": name, "index": index, "reason": "block_absent"}
    return None


def _block_issues(view, blocks):
    issues = []
    for block in blocks:
        issue = _replay_issue(view, block, _current(view, block))
        if issue:
            issues.append(issue)
    return issues


def _dependency_citation(record):
    citation = {"source": "dependency", "batch": record["batch"], "state": record["state"],
                "via": list(record["via"])}
    if record.get("receipt"):
        citation["receipt"] = record["receipt"]
    if record.get("root"):
        citation["root"] = record["root"]
    return citation


def _external(name, view):
    row = view.row(receipts.key(name))
    if row is not None:
        receipt = row.value
        return {"batch": name, "state": "confirmed", "via": [name],
                "receipt": {"seq": receipt["seq"], "digest": receipt["digest"]}}
    return {"batch": name, "state": "missing", "via": [name],
            "root": {"batch": name, "status": "waiting",
                     "evidence": [{"source": "dependency", "batch": name, "state": "missing"}]}}


def _redo(batch, evidence):
    return {"status": "redo", "dependencies": [], "evidence": evidence,
            "root": {"batch": batch, "status": "redo", "evidence": evidence}, "trail": [batch]}


def _resolve(batch, by_id, cycles, collisions, view, memo):
    if batch in memo:
        return memo[batch]

    if batch in collisions:
        citation = {"source": "plan", "batch": batch, "reason": "batch_number_collision",
                    "digests": collisions[batch]}
        memo[batch] = _redo(batch, [citation])
        return memo[batch]

    entry = by_id[batch]
    receipt_row = view.row(receipts.key(batch))
    if receipt_row is not None:
        receipt = receipt_row.value
        if receipt["digest"] == entry["digest"]:
            result = {"status": "confirmed", "dependencies": [],
                      "evidence": [_receipt_citation(batch, receipt)], "root": None, "trail": [batch]}
        else:
            citation = _receipt_citation(batch, receipt, reason="receipt_content_mismatch",
                                         submitted_digest=entry["digest"])
            result = _redo(batch, [citation])
        memo[batch] = result
        return result

    dependencies = []
    cycle_members = cycles.get(batch)
    for name in entry["depends_on"]:
        if name not in by_id:
            dependencies.append(_external(name, view))
            continue
        if cycle_members and name in cycle_members:
            root = {"batch": name, "status": "blocked",
                    "evidence": [{"source": "dependency", "batch": name, "state": "cycle",
                                  "cycle": cycle_members}]}
            dependencies.append({"batch": name, "state": "cycle", "via": [name], "root": root})
            continue
        resolved = _resolve(name, by_id, cycles, collisions, view, memo)
        record = {"batch": name, "state": resolved["status"], "via": resolved["trail"],
                  "root": resolved["root"]}
        if resolved["status"] == "confirmed":
            receipt = resolved["evidence"][0]
            record["receipt"] = {"seq": receipt["seq"], "digest": receipt["digest"]}
        dependencies.append(record)

    if cycle_members:
        evidence = [{"source": "dependency", "batch": name, "state": "cycle", "cycle": cycle_members}
                    for name in entry["depends_on"] if name in cycle_members]
        if not evidence:
            evidence = [{"source": "dependency", "batch": batch, "state": "cycle", "cycle": cycle_members}]
        memo[batch] = {"status": "blocked", "dependencies": dependencies, "evidence": evidence,
                       "root": {"batch": batch, "status": "blocked", "evidence": evidence},
                       "trail": [batch] + [name for name in entry["depends_on"]
                                           if name in cycle_members]}
        return memo[batch]

    blocking = [record for record in dependencies
                if record["state"] in {"redo", "blocked", "cycle"}]
    pending = [record for record in dependencies if record["state"] in {"ready", "waiting", "missing"}]
    if blocking:
        evidence = [_dependency_citation(record) for record in blocking]
        result = {"status": "blocked", "dependencies": dependencies, "evidence": evidence,
                  "root": blocking[0]["root"], "trail": [batch] + list(blocking[0]["via"])}
    elif pending:
        evidence = [_dependency_citation(record) for record in pending]
        result = {"status": "waiting", "dependencies": dependencies, "evidence": evidence,
                  "root": None, "trail": [batch] + list(pending[0]["via"])}
    else:
        issues = _block_issues(view, entry["blocks"])
        if issues:
            result = _redo(batch, issues)
            result["dependencies"] = dependencies
        else:
            result = {"status": "ready", "dependencies": dependencies, "evidence": [],
                      "root": None, "trail": [batch]}
    memo[batch] = result
    return result


def _current(view, block):
    row = view.row(block_key(block["track"], block["index"]))
    return row.seq if present(row) else 0


def _replay_issue(view, block, expected):
    """Why a block cannot go out as committed: position, sealing or a stale revision."""
    name, index = block["track"], block["index"]
    geometry = view.row(track_key(name))
    if geometry is None:
        return {"source": "block", "track": name, "index": index, "reason": "unknown_track"}
    if block["samples"] is not None and len(block["samples"]) != geometry.value["width"]:
        return {"source": "block", "track": name, "index": index, "reason": "width_mismatch",
                "expected_width": geometry.value["width"], "actual_width": len(block["samples"])}
    sealed_to = boundary(view.row, name)
    if index < sealed_to:
        return {"source": "block", "track": name, "index": index, "reason": "sealed",
                "sealed_to": sealed_to}
    if expected != block["expected"]:
        return {"source": "block", "track": name, "index": index, "reason": "revision_changed",
                "expected": block["expected"], "actual": expected}
    return None


def _settle_plan(entries, resolved, view):
    """Walk the plan in dependency order; each replayable batch must fit what earlier ones will claim."""
    projected = {}
    for entry in entries:
        result = resolved[entry["batch"]]
        if result["status"] != "ready":
            continue
        issue = None
        for block in entry["blocks"]:
            key = (block["track"], block["index"])
            revision = projected.get(key, ("current", None))
            expected = _current(view, block) if revision[0] == "current" else revision[1]
            issue = _replay_issue(view, block, expected)
            if issue:
                if issue["reason"] == "revision_changed" and revision[0] == "planned":
                    issue = {"source": "block", "track": block["track"], "index": block["index"],
                             "reason": "plan_conflict", "expected": block["expected"],
                             "projected": expected, "conflicts_with": revision[2]}
                break
        if issue:
            result.update(status="redo", evidence=[issue],
                          root={"batch": entry["batch"], "status": "redo", "evidence": [issue]})
            continue
        for block in entry["blocks"]:
            key = (block["track"], block["index"])
            revision = projected.get(key, ("current", None))
            expected = _current(view, block) if revision[0] == "current" else revision[1]
            projected[key] = ("planned", expected + 1, entry["batch"])


def _plan_order(entries):
    """Dependency-first order, so a blocked batch always sits behind the batch that stopped it."""
    by_id = {entry["batch"]: entry for entry in entries}
    ordered = []
    seen = set()

    def visit(batch, path):
        if batch in seen or batch not in by_id:
            return
        if batch in path:  # cycles are already marked blocked; keep them out of the order
            return
        for name in by_id[batch]["depends_on"]:
            visit(name, path | {batch})
        seen.add(batch)
        ordered.append(by_id[batch])

    for entry in entries:
        visit(entry["batch"], frozenset())
    return ordered


def _demote(ordered, resolved):
    """Walk to a fixpoint: a failed dependency blocks its dependants, a fully-ready one releases them."""
    by_id = {entry["batch"]: entry for entry in ordered}
    changed = True
    while changed:
        changed = False
        for entry in ordered:
            result = resolved[entry["batch"]]
            if result["status"] != "waiting":
                continue
            blocking = [record for record in result["dependencies"]
                        if record["state"] in ("redo", "blocked", "cycle")]
            if blocking:
                evidence = [_dependency_citation(record) for record in blocking]
                result.update(status="blocked", evidence=evidence, root=blocking[0]["root"],
                              trail=[entry["batch"]] + list(blocking[0]["via"]))
                changed = True
            elif all(record["state"] in ("ready", "confirmed") for record in result["dependencies"]):
                result.update(status="ready", evidence=[], root=None, trail=[entry["batch"]])
                changed = True
        for entry in ordered:
            for record in resolved[entry["batch"]]["dependencies"]:
                if record["batch"] in by_id:
                    dependency = resolved[record["batch"]]
                    record["state"] = dependency["status"]
                    record["via"] = dependency["trail"]
                    record["root"] = dependency["root"]
                elif record["state"] == "missing":
                    record["root"] = {"batch": record["batch"], "status": "waiting",
                                      "evidence": [{"source": "dependency", "batch": record["batch"],
                                                    "state": "missing"}]}


def _cause(result):
    if result["status"] in ("confirmed", "ready"):
        return None
    if result["status"] == "blocked":
        return "dependency"
    if result["status"] == "waiting":
        if any(record["state"] == "missing" for record in result["dependencies"]):
            return "dependency_unconfirmed"
        return "dependency_order"
    reasons = {item.get("reason") for item in result["evidence"] if isinstance(item, dict)}
    if reasons & {"receipt_content_mismatch"}:
        return "receipt"
    if reasons & {"batch_number_collision", "plan_conflict"}:
        return "plan"
    return "position"


def plan(volume, data):
    entries, collisions, expected_seq = _manifest(data)
    ticket = data.get("ticket")
    view = volume.view(ticket)
    if expected_seq is not None and view.seq != expected_seq:
        raise RequestError(409, "view_changed", "视图修订已变化，请刷新或固定观察票后重算",
                           expected_seq=expected_seq, actual_seq=view.seq)
    by_id = {entry["batch"]: entry for entry in entries}
    cycles = _cycles(entries)
    memo = {}
    resolved = {entry["batch"]: _resolve(entry["batch"], by_id, cycles, collisions, view, memo)
                for entry in entries}
    ordered = _plan_order(entries)
    while True:
        before = {name: resolved[name]["status"] for name in resolved}
        _settle_plan(ordered, resolved, view)
        _demote(ordered, resolved)
        after = {name: resolved[name]["status"] for name in resolved}
        if before == after:
            break
    counts = {status: 0 for status in STATUSES}
    replay = []
    batches = []
    for entry in entries:
        result = resolved[entry["batch"]]
        counts[result["status"]] += 1
        item = {
            "batch": entry["batch"],
            "status": result["status"],
            "cause": _cause(result),
            "digest": entry["digest"],
            "blocks": len(entry["blocks"]),
            "depends_on": list(entry["depends_on"]),
            "dependencies": result["dependencies"],
            "evidence": result["evidence"],
        }
        if entry["batch"] in collisions:
            item["digests"] = collisions[entry["batch"]]
        if result["status"] == "blocked" and result["root"]:
            item["stopped_after"] = result["root"]["batch"]
        batches.append(item)
    for entry in ordered:
        if resolved[entry["batch"]]["status"] == "ready":
            replay.append({"batch": entry["batch"], "blocks": entry["blocks"],
                           "depends_on": list(entry["depends_on"])})
    return {
        "format": FORMAT,
        "read_only": True,
        "view": {"volume": view.volume, "seq": view.seq,
                 "ticket": ticket if isinstance(ticket, str) else None},
        "summary": {"batches": len(entries), **counts},
        "replay": replay,
        "batches": batches,
    }
