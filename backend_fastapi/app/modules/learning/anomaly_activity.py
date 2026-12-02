"""Closed campus weeks and the observations behind each RF-05 signal."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import LIMA, campus_now
from app.models import DetallePermiso, Permiso
from app.modules.learning.features import Features, Sample, utc_assumed, week_start
from app.modules.learning.models import Attempt

REJECTIONS = {
    "SCHEDULE_CONFLICT", "GROUP_DAILY_LIMIT", "GROUP_WEEKLY_LIMIT",
    "GROUP_REQUEST_TIME_RESTRICTION", "BLOCKED_DATE",
}
SUCCESS = {"registrado", "creado"}
WEEK = timedelta(weeks=1)
Slot = tuple[int, str]


def parse_slot(value: str) -> Slot | None:
    """Both court:hour:minute and court:date:hour:minute exist in historical data."""
    parts = value.split(":")
    if len(parts) not in (3, 4):
        return None
    try:
        court = int(parts[0])
        if len(parts) == 4:
            date.fromisoformat(parts[1])
        hour = time.fromisoformat(":".join(parts[-2:]))
    except ValueError:
        return None
    return (court, hour.strftime("%H:%M")) if court > 0 else None


@dataclass
class WeekActivity:
    counts: Counter[str] = field(default_factory=Counter)
    attempts_by_slot: Counter[Slot] = field(default_factory=Counter)
    requests_by_slot: Counter[Slot] = field(default_factory=Counter)
    events: list[dict[str, Any]] = field(default_factory=list)
    event_count: int = 0
    missing_cancel_date: int = 0


def anomaly_features(
    counts: Counter[str], repeated: int, previous: list[int], request_slots: Counter[Slot] | None = None,
) -> Features:
    typical = sum(previous) / len(previous) if previous else 0.0
    slots = request_slots or Counter()
    maximum = max(slots.values(), default=0)
    known_outcomes = counts["intentos"] - counts["intentos_resultado_desconocido"]
    return {
        "solicitudes": counts["solicitudes"],
        "cancelaciones": counts["cancelaciones"],
        "intentos": counts["intentos"],
        "intentos_rechazados": counts["intentos_rechazados"],
        "repeticiones_franja": repeated,
        "solicitudes_media_previa": typical,
        "aumento_solicitudes": max(0.0, counts["solicitudes"] - typical) if previous else 0.0,
        "concentracion_franja": maximum / slots.total() if slots else 0.0,
        "max_solicitudes_franja": maximum,
        "fraccion_rechazos": counts["intentos_rechazados"] / known_outcomes if known_outcomes else 0.0,
    }


class ActivityHistory:
    def __init__(self, start: date, end: date, *, evidence_from: date | None = None) -> None:
        self.start = start
        self.end = end
        self.evidence_from = evidence_from
        self.buckets: dict[tuple[int, date], WeekActivity] = defaultdict(WeekActivity)
        self.first_seen: dict[int, date] = {}

    def bucket(self, owner: int, moment: datetime) -> WeekActivity:
        week = week_start(moment.astimezone(LIMA).date())
        self.first_seen[owner] = min(week, self.first_seen.get(owner, week))
        return self.buckets[owner, week]

    def observe(
        self, owner: int, moment: datetime, kind: str, record: int, permit: int | None,
        result: str, slots: tuple[Slot, ...] = (),
    ) -> None:
        local = moment.astimezone(LIMA)
        week = week_start(local.date())
        if not self.start - 4 * WEEK <= week < self.end:
            return
        bucket = self.bucket(owner, moment)
        bucket.counts[kind] += 1
        if kind == "intentos":
            if result in REJECTIONS:
                bucket.counts["intentos_rechazados"] += 1
            elif result not in SUCCESS:
                bucket.counts["intentos_resultado_desconocido"] += 1
            bucket.attempts_by_slot.update(slots)
        elif kind == "solicitudes":
            # A permit can cover multiple dates with the same court and start hour.
            bucket.requests_by_slot.update(set(slots))
        if self.evidence_from is not None and week >= self.evidence_from:
            bucket.event_count += 1
            court, hour = slots[0] if slots else (None, None)
            bucket.events.append({
                "id": record, "tipo": kind, "fecha": local.isoformat(), "permiso_id": permit,
                "losa_id": court, "hora": hour, "resultado": result,
                "franjas": [{"losa_id": c, "hora": h} for c, h in dict.fromkeys(slots)],
            })
            if len(bucket.events) >= 80:
                bucket.events = sorted(bucket.events, key=_event_order, reverse=True)[:40]

    def weeks(self, owner: int, week: date) -> list[tuple[date, WeekActivity]]:
        return [
            (day, self.buckets.get((owner, day), WeekActivity()))
            for lag in range(4, -1, -1)
            if (day := week - WEEK * lag) >= self.first_seen[owner]
        ]

    def sample(self, owner: int, week: date) -> Sample:
        previous = self.weeks(owner, week)
        current = previous[-1][1]
        feats = anomaly_features(
            current.counts, max(current.attempts_by_slot.values(), default=0),
            [bucket.counts["solicitudes"] for _, bucket in previous[:-1]], current.requests_by_slot,
        )
        return Sample(datetime.combine(week + WEEK, time.min, LIMA), feats, subject=owner)

    def samples(self) -> list[Sample]:
        return [
            self.sample(owner, week)
            for owner, week in sorted(self.buckets, key=lambda key: (key[1], key[0]))
            if self.start <= week < self.end and self.buckets[owner, week].counts
        ]

    def evidence(self, owner: int, week: date) -> dict[str, Any]:
        weeks = self.weeks(owner, week)
        current = weeks[-1][1]
        past = [b for _, b in weeks[:-1]]
        dominant = current.requests_by_slot.most_common(1)
        dominant_slot = dominant[0][0] if dominant else None
        observed = dominant[0][1] if dominant else 0
        signals = [
            ("Solicitudes registradas", current.counts["solicitudes"],
             [b.counts["solicitudes"] for b in past]),
            ("Intentos rechazados", current.counts["intentos_rechazados"],
             [b.counts["intentos_rechazados"] for b in past]),
            ("Permisos cancelados", current.counts["cancelaciones"],
             [b.counts["cancelaciones"] for b in past]),
            ("Solicitudes en la franja más repetida", observed,
             [b.requests_by_slot.get(dominant_slot, 0) if dominant_slot else 0 for b in past]),
        ]
        ordered = sorted(current.events, key=_event_order, reverse=True)
        return {
            "periodo_inicio": week.isoformat(),
            "periodo_fin_exclusivo": datetime.combine(week + WEEK, time.min, LIMA).isoformat(),
            "variables": self.sample(owner, week).features,
            "semanas": [
                {"inicio": day.isoformat(),
                 **{k: b.counts[k] for k in ("solicitudes", "intentos", "cancelaciones")}}
                for day, b in weeks
            ],
            "mapa": [
                {"losa_id": court, "hora": hour, "cantidad": count}
                for (court, hour), count in sorted(current.requests_by_slot.items())
            ],
            "eventos": ordered[:40],
            "senales": [
                {"nombre": name, "observado": value, "referencia": sum(refs) / len(refs) if refs else None,
                 "unidad": "por semana"} for name, value, refs in signals
            ],
            "calidad": {
                "cancelaciones_sin_fecha": current.missing_cancel_date,
                "eventos_omitidos": max(0, current.event_count - 40),
                "intentos_resultado_desconocido": current.counts["intentos_resultado_desconocido"],
                "semanas_de_referencia": len(past),
            },
        }


def _event_order(event: dict[str, Any]) -> tuple[str, str, int]:
    return event["fecha"], event["tipo"], event["id"]


async def activity_history(db: AsyncSession, *, for_scan: bool = False) -> ActivityHistory:
    end = week_start(campus_now().date())
    # The scan only scores the four most recently closed weeks.
    start = end - (4 if for_scan else 52) * WEEK
    history = ActivityHistory(start, end, evidence_from=start if for_scan else None)
    lower = datetime.combine(start - 4 * WEEK, time.min, LIMA)
    upper = datetime.combine(end, time.min, LIMA)
    attempts = await db.stream(select(Attempt).where(
        Attempt.ocurrido >= lower, Attempt.ocurrido < upper
    ).execution_options(yield_per=1000))
    async for attempt in attempts.scalars():
        slot = parse_slot(attempt.franja)
        history.observe(attempt.usuario_id, attempt.ocurrido, "intentos", attempt.id, attempt.permiso_id,
                        attempt.resultado, (slot,) if slot else ())

    # fecha_creacion is campus civil time; FastAPI writes fecha_decision as naive UTC.
    civil_lo, civil_hi = lower.replace(tzinfo=None), upper.replace(tzinfo=None)
    utc_lo, utc_hi = (dt.astimezone(UTC).replace(tzinfo=None) for dt in (lower, upper))
    bookings = (
        select(Permiso.id_u, Permiso.id_p, Permiso.fecha_creacion, Permiso.estado,
               Permiso.fecha_decision, DetallePermiso.id_l, DetallePermiso.hora_inicio)
        .outerjoin(DetallePermiso, DetallePermiso.id_p == Permiso.id_p)
        .where(Permiso.id_u.is_not(None), Permiso.autor == "Usuario", or_(
            and_(Permiso.fecha_creacion >= civil_lo, Permiso.fecha_creacion < civil_hi),
            and_(Permiso.estado == "Cancelado", Permiso.fecha_decision >= utc_lo,
                 Permiso.fecha_decision < utc_hi),
        )).order_by(Permiso.id_p, DetallePermiso.id_d)
    )
    # Hold only one permit at a time, including when its details span two driver fetches.
    pending: list[Any] = []
    stream = await db.stream(bookings.execution_options(yield_per=1000))
    async for row in stream:
        if pending and pending[-1].id_p != row.id_p:
            _record_permit(history, pending)
            pending = []
        pending.append(row)
    if pending:
        _record_permit(history, pending)
    return history


def _record_permit(history: ActivityHistory, records: list[Any]) -> None:
    row = records[0]
    slots = tuple(dict.fromkeys(
        (r.id_l, r.hora_inicio.strftime("%H:%M")) for r in records if r.id_l is not None and r.hora_inicio
    ))
    if row.fecha_creacion:
        created = row.fecha_creacion.replace(tzinfo=LIMA)
        history.observe(row.id_u, created, "solicitudes", row.id_p, row.id_p, "Solicitud registrada", slots)
        undated = row.estado == "Cancelado" and row.fecha_decision is None
        if undated and history.start <= created.date() < history.end:
            # Completeness only; an undated cancellation is never a dated model feature.
            history.bucket(row.id_u, created).missing_cancel_date += 1
    if row.estado == "Cancelado" and row.fecha_decision:
        history.observe(row.id_u, utc_assumed(row.fecha_decision), "cancelaciones", row.id_p, row.id_p,
                        "Permiso cancelado", slots)
