import copy


def merge_hint_candidates(candidate_rules, hint_candidates, limit):
    if not hint_candidates:
        return candidate_rules

    merged_candidates = [
        copy.deepcopy(rule)
        for rule in candidate_rules
    ]
    included_paths = {
        rule.get("classification_path", "")
        for rule in merged_candidates
    }
    for candidate, insert_policy in hint_candidates:
        path = candidate.get("classification_path", "")
        if not path or path in included_paths:
            continue

        if len(merged_candidates) < limit:
            merged_candidates.append(candidate)
            included_paths.add(path)
        elif insert_policy != "append_only" and limit > 0:
            removed = merged_candidates[-1]
            included_paths.discard(removed.get("classification_path", ""))
            merged_candidates[-1] = candidate
            included_paths.add(path)

    return merged_candidates[:limit]
