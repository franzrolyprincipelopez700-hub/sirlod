"""Reproducible booking events, isolated from application accounts and disciplinary records."""

from dataclasses import replace
from datetime import date, datetime, time, timedelta
from random import Random
from typing import Literal

from app.core.clock import LIMA
from app.modules.learning.anomaly_activity import WEEK, ActivityHistory, Slot
from app.modules.learning.features import SEED, Sample

Scenario = Literal["habitual", "acaparamiento"]


def _simulate_week(
    history: ActivityHistory, week: date, owner: int, rng: Random, requests: int, conflicts: int,
    cancellations: int, preferred: Slot, same_slot_share: float, *, through_day: int = 6,
) -> None:
    # Each permit has one successful submission; refusals are distinct attempts without a permit.
    start = datetime.combine(week, time(8), LIMA)
    cancelled = set(rng.sample(range(requests), k=min(requests, cancellations)))
    for index in range(requests + conflicts):
        day = index * 7 // (requests + conflicts)
        at = start + timedelta(days=day, minutes=10 + (index * 19) % 540)
        if day > through_day:
            break
        slot = preferred
        if rng.random() >= same_slot_share:
            slot = (rng.randint(1, 5), f"{rng.randint(9, 19):02}:00")
        record = (week.toordinal() * 100 + owner) * 1000 + index + 1
        # Distribute refusals over the week instead of putting every conflict after every permit.
        successes_before = index * requests // (requests + conflicts)
        accepted = (index + 1) * requests // (requests + conflicts) > successes_before
        if accepted:
            history.observe(owner, at, "solicitudes", record, record, "Solicitud registrada", (slot,))
            history.observe(owner, at, "intentos", record, record, "registrado", (slot,))
            if successes_before in cancelled:
                history.observe(owner, at + timedelta(minutes=20), "cancelaciones",
                                record, record, "Permiso cancelado", (slot,))
        else:
            history.observe(owner, at, "intentos", record, None, "SCHEDULE_CONFLICT", (slot,))


def demo_anomaly_samples() -> list[Sample]:
    rng = Random(SEED)
    first = date(2025, 1, 6)
    history = ActivityHistory(first, first + WEEK * 32)
    labels: dict[tuple[int, date], int] = {}
    for index in range(32):
        week = first + WEEK * index
        for owner in range(1, 31):
            unusual = rng.random() < .05
            profile = owner % 5
            if unusual:
                requests, conflicts = rng.randint(6, 15), rng.randint(7, 24)
                cancellations = rng.randint(1, 5)
                share = rng.uniform(.70, 1)
            else:
                requests = rng.randint(4, 8) if profile == 0 else rng.randint(1, 5)
                conflicts, cancellations = rng.randint(0, 3), rng.randint(0, 1)
                # A popular session or a regular team legitimately reuses its preferred slot.
                share = .95 if profile in (0, 1) else rng.uniform(.1, .65)
            _simulate_week(history, week, owner, rng, requests, conflicts, cancellations,
                           (1 + owner % 5, "17:00"), share)
            labels[owner, week + WEEK] = int(unusual)
    return [
        replace(row, label=labels[int(row.subject or 0), row.moment.date()])
        for row in history.samples()
    ]


def scenario_history(kind: Scenario, step: int) -> tuple[ActivityHistory, date]:
    # A fixed calendar after the synthetic training period makes the replay reproducible.
    first = date(2026, 1, 5)
    week = first + WEEK * 4
    history = ActivityHistory(first, week + WEEK, evidence_from=week)
    for index, count in enumerate((4, 5, 4, 5)):
        _simulate_week(history, first + WEEK * index, 1, Random(700 + index), count, 1, 0, (2, "17:00"), .85)
    requests, conflicts, cancellations = (5, 1, 0) if kind == "habitual" else (15, 21, 5)
    rng = Random(990 if kind == "habitual" else 991)
    share = .9 if kind == "habitual" else .85
    _simulate_week(history, week, 1, rng, requests, conflicts, cancellations,
                   (2, "17:00"), share, through_day=(0, 2, 4, 6)[step - 1])
    return history, week
