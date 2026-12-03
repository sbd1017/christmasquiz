"""Leaderboard ordering: standard competition ranking, optional tie-breaker."""


def competition_rank(rows, key):
    """Sort rows by key (best first) and number them 1, 2, 2, 4 ... Rows with equal keys share a rank."""
    ordered = sorted(rows, key=key)
    ranked = []
    for i, row in enumerate(ordered):
        if i and key(row) == key(ordered[i - 1]):
            rank = ranked[-1]["rank"]
        else:
            rank = i + 1
        ranked.append({**row, "rank": rank})
    return ranked


def tiebreak_distance(answer, correct):
    """How far a team's number is from the correct figure; None if they gave no usable number."""
    try:
        return abs(float(answer) - float(correct))
    except (TypeError, ValueError):
        return None


def leaderboard(totals, names, distances=None):
    """totals: {team_id: points}; distances: {team_id: distance or None} when the tie-breaker is published.

    Teams level on points are separated by tie-breaker distance (closest first) only when one is given;
    a team without a tie-breaker answer comes after those with one.
    """
    rows = [{"team_id": t, "name": names[t], "total": totals[t]} for t in totals]
    if distances is None:
        def key(r):
            return (-r["total"],)
    else:
        for r in rows:
            r["distance"] = distances.get(r["team_id"])

        def key(r):
            d = r["distance"]
            return (-r["total"], d is None, d if d is not None else 0)
    ranked = competition_rank(rows, key)
    # Stable display order for teams sharing a rank.
    return sorted(ranked, key=lambda r: (r["rank"], r["name"].lower()))
