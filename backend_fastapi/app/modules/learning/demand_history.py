from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from math import cos, sin, tau

from app.core.clock import LIMA
from app.modules.learning.features import Features, Sample, calendar

DAY = timedelta(days=1)
WEEK = timedelta(weeks=1)
HISTORY_LOOKBACK = 8


@dataclass
class DemandHistory:
    closed_before: date
    courts: dict[int, int]
    slots: range | tuple[int, ...]
    blocked: set[date]
    first_observed: dict[int, date]
    occupied: set[tuple[int, date, int]]
    totals: Counter[tuple[int, date]] = field(init=False)

    def __post_init__(self) -> None:
        self.totals = Counter((court, day) for court, day, _ in self.occupied)

    def _observed(self, court: int, day: date) -> bool:
        first = self.first_observed.get(court)
        return first is not None and first <= day < self.closed_before and day not in self.blocked

    def frequency(self, court: int, day: date, hour: int) -> float | None:
        # Keep the historical fallback independent of the trained estimator.
        first = self.first_observed.get(court)
        if first is None:
            return None
        start = first + DAY * ((day.weekday() - first.weekday()) % 7)
        observations = visits = 0
        while start < min(day, self.closed_before):
            if start not in self.blocked:
                observations += 1
                visits += (court, start, hour) in self.occupied
            start += WEEK
        return visits / observations if observations >= 4 else None

    def features(self, day: date, hour: int, court: int) -> Features:
        # Prediction and evaluation use only completed days preceding the forecast.
        cutoff = min(day, self.closed_before)
        latest = cutoff - DAY * ((cutoff.weekday() - day.weekday() - 1) % 7 + 1)
        weekly: list[int | None] = []
        for week in range(HISTORY_LOOKBACK):
            past = latest - WEEK * week
            weekly.append(int((court, past, hour) in self.occupied) if self._observed(court, past) else None)
        known = [value for value in weekly if value is not None]
        previous = cutoff - DAY
        recent = [
            int((court, past, hour) in self.occupied)
            for days in range(1, 29)
            if self._observed(court, past := cutoff - DAY * days)
        ]
        year_angle = tau * (day.timetuple().tm_yday - 1) / 365.25
        return {
            **calendar(day, hour, court, self.courts[court]),
            "ocupacion_semana_1": weekly[0] if weekly[0] is not None else -1,
            "ocupacion_semana_2": weekly[1] if weekly[1] is not None else -1,
            "ocupacion_semana_4": weekly[3] if weekly[3] is not None else -1,
            "frecuencia_losa_franja": sum(known) / len(known) if known else -1.0,
            "frecuencia_reciente_franja": sum(recent) / len(recent) if recent else -1.0,
            "semanas_observadas": len(known),
            "estacion_seno": sin(year_angle),
            "estacion_coseno": cos(year_angle),
            "carga_dia_anterior": self.totals[court, previous] / len(self.slots)
            if self._observed(court, previous) and self.slots else -1.0,
        }

    def samples(self) -> list[Sample]:
        result = []
        for court, day in self.first_observed.items():
            while day < self.closed_before:
                if day not in self.blocked:
                    for hour in self.slots:
                        moment = datetime.combine(day, time(hour), LIMA)
                        result.append(Sample(
                            moment, self.features(day, hour, court), int((court, day, hour) in self.occupied),
                            moment + timedelta(hours=1),
                        ))
                day += DAY
        return result
