import random
from collections import defaultdict
from dataclasses import dataclass

from estratos.models import Report

URBAN_MUNICIPALITY = "Córdoba"


@dataclass(frozen=True)
class KeySplit:
    dev: list[str]
    heldout: list[str]


def pick_key_split(
    reports: list[Report],
    *,
    exclude: set[str],
    n_dev: int = 10,
    n_heldout: int = 20,
    seed: int = 29,
) -> KeySplit:
    """Choose the answer-key reports and split them into development and held-out handles.

    Strata are (decade of campaign year) x (urban if municipality is Córdoba city, else
    rural). Picks go round-robin over the strata present, oldest decade first and urban
    before rural, random within a stratum. Every third pick goes to dev until it is full,
    the rest to held-out, so both sets cover the decades. Undated reports are never picked.
    """
    rng = random.Random(seed)
    strata: defaultdict[tuple[int, bool], list[str]] = defaultdict(list)
    for r in sorted(reports, key=lambda r: r.handle):
        if r.campaign_year is None or r.handle in exclude:
            continue
        rural = r.municipality != URBAN_MUNICIPALITY
        strata[(r.campaign_year // 10, rural)].append(r.handle)
    queues = [strata[key] for key in sorted(strata)]
    for queue in queues:
        rng.shuffle(queue)

    total = n_dev + n_heldout
    picks: list[str] = []
    while len(picks) < total and any(queues):
        for queue in queues:
            if queue and len(picks) < total:
                picks.append(queue.pop(0))

    dev: list[str] = []
    heldout: list[str] = []
    for i, handle in enumerate(picks):
        if i % 3 == 0 and len(dev) < n_dev:
            dev.append(handle)
        else:
            heldout.append(handle)
    return KeySplit(dev=dev, heldout=heldout)
