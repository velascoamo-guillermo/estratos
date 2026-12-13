import random
from collections import defaultdict

from estratos.models import Report


def pick_sample(reports: list[Report], n: int, *, seed: int = 13) -> list[Report]:
    """Pick up to n reports spread across decades of campaign year.

    Round-robin over decades, oldest first, random within a decade. Reports without
    a campaign year are used only after every dated report has been picked.
    """
    rng = random.Random(seed)
    by_decade: defaultdict[int, list[Report]] = defaultdict(list)
    undated: list[Report] = []
    for r in sorted(reports, key=lambda r: r.handle):
        if r.campaign_year is None:
            undated.append(r)
        else:
            by_decade[r.campaign_year // 10].append(r)
    queues = [by_decade[d] for d in sorted(by_decade)]
    for queue in queues:
        rng.shuffle(queue)
    rng.shuffle(undated)
    queues.append(undated)  # last: drawn from only once the dated queues are empty

    picks: list[Report] = []
    while len(picks) < n and any(queues):
        for queue in queues[:-1] if any(queues[:-1]) else queues[-1:]:
            if queue and len(picks) < n:
                picks.append(queue.pop(0))
    return picks
