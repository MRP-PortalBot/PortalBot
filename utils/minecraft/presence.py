"""Presence reconciliation adapted from The Captain."""


def prefer_presence(stories, samples, *, max_gap=45):
    """Use complete polling windows as authoritative; retain Stories only in gaps.

    A transition is timestamped at its first observation, not claimed as an exact login.
    Never extend online state past the final sample or across a polling outage.
    """
    coverage, primary = [], []
    previous = None
    for stamp, online in sorted(samples, key=lambda item: item[0]):
        if online is None:
            previous = None
            continue
        if previous:
            start, before = previous
            if 0 < (stamp-start).total_seconds() <= max_gap:
                coverage.append((start, stamp))
                primary.extend((xuid, start, stamp) for xuid in before)
        previous = stamp, set(online)
    # Merge contiguous coverage to avoid per-sample subtraction work.
    merged = []
    for a, b in coverage:
        if merged and a <= merged[-1][1]:
            merged[-1] = merged[-1][0], max(b, merged[-1][1])
        else:
            merged.append((a, b))
    output = list(primary)
    for xuid, a, b in stories:
        pieces = [(a, b)]
        for lo, hi in merged:
            pieces = [(c, d) for start, end in pieces for c, d in
                      ((start, min(end, lo)), (max(start, hi), end)) if c < d]
        output.extend((xuid, start, end) for start, end in pieces)
    return output
