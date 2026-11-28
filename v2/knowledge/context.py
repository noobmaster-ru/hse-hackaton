"""Serialize bounded derived knowledge. Historical code, locators and I/O stay private."""
from .loader import encode
from .retrieval import plain


def _pick(record, fields):
    return {key: plain(record[key]) for key in fields.split() if record.get(key)}


def build_bundle(snapshot, settings, ranking, presented, round_number):
    limit = settings["max_context_bytes"]
    data = {"bundles": []}
    selected = []
    dropped = []
    seen_patterns = set(presented)
    seen_cases = set()
    bindings = {}
    truncated = False

    def size():
        return len(encode(data).encode("utf-8"))

    for item in ranking["ranking"]:
        pid = item["pattern_id"]
        if pid in seen_patterns or pid not in snapshot.patterns:
            continue
        if len(selected) >= settings["patterns_per_round"]:
            break
        p = snapshot.patterns[pid]
        # Preserve exceptions and conditions even when they cost more bytes.
        core = _pick(p, "id name wrong_assumption trigger_conditions preconditions non_applicable_when knowledge_status")
        block = {"pattern": core, "cases": [], "recipes": []}
        data["bundles"].append(block)
        if size() > limit:
            data["bundles"].pop()
            dropped.append({"id": pid, "reason": "pattern_exceeds_budget"})
            truncated = True
            continue
        seen_patterns.add(pid)
        selected.append((item, p, block))

    # Allocate space across the round: all core patterns first, then linked
    # constructions and case summaries, then optional descriptive details.
    for kind in ("recipes", "cases"):
        for item, pattern, block in selected:
            emitted = 0
            for hit in item[kind]:
                if emitted >= settings[kind + "_per_pattern"]:
                    break
                ident = hit["id"]
                ids = pattern["recipe_ids" if kind == "recipes" else "case_ids"]
                records = snapshot.recipes if kind == "recipes" else snapshot.cases
                if ident not in ids or ident not in records:
                    continue
                row = records[ident]
                if (kind == "cases" and ident in seen_cases) or (kind == "recipes" and ident in bindings):
                    # The referenced card already appears earlier in this block of JSON.
                    field = "case_refs" if kind == "cases" else "recipe_refs"
                    refs = block.setdefault(field, [])
                    refs.append(ident)
                    if size() > limit:
                        refs.pop()
                        if not refs:
                            del block[field]
                        truncated = True
                        dropped.append({"id": ident, "reason": "reference_exceeds_budget"})
                        continue
                    if kind == "recipes":
                        bindings[ident].append(pattern["id"])
                    emitted += 1
                    continue
                if kind == "recipes":
                    child = _pick(row, "id name preconditions construction_steps validity_constraints non_applicable_when verification_hint knowledge_status")
                else:
                    child = _pick(row, "id evidence_status archive_observation")
                    child.update(_pick(row["bug"], "root_cause_status generalization"))
                    if row["problem"]["summary"]:
                        child["problem_summary"] = row["problem"]["summary"]
                    if row["problem"]["input_structure"]:
                        child["input_structure"] = row["problem"]["input_structure"]
                    if row["bug"]["summary"]:
                        child["bug_summary"] = row["bug"]["summary"]
                block[kind].append(child)
                if size() > limit:
                    block[kind].pop()
                    truncated = True
                    dropped.append({"id": ident, "reason": "child_exceeds_budget"})
                    continue
                if kind == "recipes":
                    bindings[ident] = [pattern["id"]]
                else:
                    seen_cases.add(ident)
                emitted += 1
    for _, p, block in selected:
        for key, val in _pick(p, "code_signals algorithm_tags problem_tags data_structure_tags").items():
            block["pattern"][key] = val
            if size() > limit:
                del block["pattern"][key]
                truncated = True
                dropped.append({"id": p["id"], "field": key, "reason": "field_exceeds_budget"})
    if not selected and size() > limit:
        # Zero output bytes signal abstention. An empty envelope can itself
        # exceed a very small configured budget; no JSON is sent in this case.
        nbytes = 0
    else:
        nbytes = size()
    provenance = {i: [_pick(p, "source_id record_locator") for p in snapshot.cases[i]["provenance"]]
                  for i in sorted(seen_cases)}
    return {"data": data, "round": round_number, "provenance": provenance, "pattern_ids": [p["id"] for _, p, _ in selected],
            "case_ids": sorted(seen_cases), "recipe_ids": list(bindings), "recipe_patterns": bindings,
            "bytes": nbytes, "truncated": truncated, "dropped": dropped}
