import asyncio
import re
from collections import Counter
from datetime import date, datetime
from typing import Any

import httpx
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from app.core.clock import LIMA, campus_now, utc_now
from app.core.exceptions import AppError
from app.integrations.unheval import academic_profiles
from app.models import DetallePermiso, Losa, Permiso, Trabajador, User
from app.modules.learning import discipline
from app.modules.learning.datasets import latest_attendance
from app.modules.learning.models import SEEDED_ATTENDANCE_EVIDENCE, Attendance, Incident
from app.modules.learning.schemas import IncidentIn, SecurityIncidentIn
from app.modules.learning.service import attendance_context

PAGE_SIZE = 100


def _closed(start: date, end: date) -> tuple[ColumnElement[bool], ...]:
    if start > end or (end - start).days > 31:
        raise AppError("Usa un intervalo de hasta 32 días", 422)
    now = campus_now()
    return (
        DetallePermiso.fecha.between(start, end),
        Permiso.estado == "Aceptado",
        or_(
            DetallePermiso.fecha < now.date(),
            and_(DetallePermiso.fecha == now.date(), DetallePermiso.hora_fin <= now.time()),
        ),
    )


def _verify_closed(detail: DetallePermiso, permit: Permiso) -> datetime:
    if permit.estado != "Aceptado" or permit.id_u is None:
        raise AppError("El turno debe pertenecer a un permiso aceptado con titular", 409)
    closed_at = datetime.combine(detail.fecha, detail.hora_fin, LIMA)
    if closed_at > utc_now():
        raise AppError("El turno debe haber concluido antes de registrar una falta", 409)
    return closed_at


async def _latest(db: AsyncSession, detail_id: int) -> Attendance | None:
    return await db.scalar(
        select(Attendance)
        .where(
            Attendance.detalle_id == detail_id,
            ~Attendance.evidencia.regexp_match(SEEDED_ATTENDANCE_EVIDENCE),
        )
        .order_by(Attendance.id.desc())
        .limit(1)
    )


async def record(db: AsyncSession, detail_id: int, evidence: str, actor: int) -> Attendance:
    if re.fullmatch(SEEDED_ATTENDANCE_EVIDENCE, evidence):
        raise AppError("Indica la fuente y el hecho verificado para registrar la inasistencia", 422)
    detail, permit, _ = await attendance_context(db, detail_id, lock=True)
    _verify_closed(detail, permit)
    previous = await _latest(db, detail_id)
    if previous is not None and previous.resultado == "inasistencia":
        if previous.evidencia == evidence:
            return previous
        raise AppError("Ya existe una inasistencia vigente para este turno", 409)
    if previous is not None and previous.resultado == "asistio":
        raise AppError("El turno tiene evidencia histórica de asistencia", 409)
    absence = Attendance(detalle_id=detail_id, actor_id=actor, resultado="inasistencia", evidencia=evidence)
    db.add(absence)
    await db.flush()
    return absence


async def annul(db: AsyncSession, detail_id: int, absence_id: int, reason: str, actor: int) -> Attendance:
    if re.fullmatch(SEEDED_ATTENDANCE_EVIDENCE, reason):
        raise AppError("Explica el motivo comprobado de la anulación", 422)
    detail, permit, _ = await attendance_context(db, detail_id, lock=True)
    _verify_closed(detail, permit)
    previous = await _latest(db, detail_id)
    if previous is None or previous.id != absence_id or previous.resultado != "inasistencia":
        raise AppError("Selecciona una inasistencia vigente para anularla", 409)
    if await db.scalar(
        select(Incident.id)
        .where(Incident.asistencia_id == previous.id, Incident.estado.in_(("pendiente", "confirmado")))
        .limit(1)
    ):
        raise AppError("Resuelve primero el incidente vinculado en Alertas de actividad", 409)
    # Supersede the evidence while preserving the original row and its audit history.
    correction = Attendance(detalle_id=detail_id, actor_id=actor, resultado="sin_verificar", evidencia=reason)
    db.add(correction)
    await db.flush()
    return correction


async def record_incident(
    db: AsyncSession, detail_id: int, payload: SecurityIncidentIn, actor: int
) -> Incident:
    detail, permit, _ = await attendance_context(db, detail_id)
    _verify_closed(detail, permit)
    assert permit.id_u is not None
    # RF-05 reviews lock the user before the permission. Use the same order here.
    await discipline.lock_user(db, permit.id_u)
    await db.refresh(permit, with_for_update=True)
    occurred = _verify_closed(detail, permit)
    assert permit.id_u is not None
    if payload.falta_id is not None:
        absence = await _latest(db, detail_id)
        if absence is None or absence.id != payload.falta_id or absence.resultado != "inasistencia":
            raise AppError("La inasistencia debe estar vigente y corresponder al turno", 409)
    return await discipline.create_case(
        db, IncidentIn(
            usuario_id=permit.id_u,
            ocurrido=occurred,
            asistencia_id=payload.falta_id,
            referencia_hecho=f"Turno #{detail_id} · {payload.referencia_hecho[:1960]}",
            evidencia=payload.evidencia,
        ), actor,
    )


def _turn(detail: DetallePermiso, court: str, user: User) -> dict[str, Any]:
    return {
        "detalle_id": detail.id_d,
        "permiso_id": detail.id_p,
        "usuario_id": user.id_u,
        "codigo": user.codigo,
        "rol": user.rol,
        "losa": court,
        "fecha": detail.fecha,
        "hora_inicio": detail.hora_inicio,
        "hora_fin": detail.hora_fin,
    }


async def security_turns(
    db: AsyncSession,
    start: date,
    end: date,
    *,
    search: str = "",
    permit_id: int | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    latest = latest_attendance()
    query = (
        select(DetallePermiso, Losa.nombre, User, Attendance)
        .select_from(DetallePermiso)
        .join(Permiso)
        .join(Losa)
        .join(User, User.id_u == Permiso.id_u)
        .outerjoin(latest, latest.c.detalle_id == DetallePermiso.id_d)
        .outerjoin(Attendance, Attendance.id == latest.c.latest)
        .where(*_closed(start, end), Attendance.resultado.is_distinct_from("asistio"))
        .order_by(DetallePermiso.fecha.desc(), DetallePermiso.hora_inicio, DetallePermiso.id_d)
        .offset(offset)
        .limit(PAGE_SIZE + 1)
    )
    if search:
        query = query.where(User.codigo.contains(search, autoescape=True))
    if permit_id is not None:
        query = query.where(Permiso.id_p == permit_id)
    rows = (await db.execute(query)).all()
    turns = []
    for detail, court, user, current in rows[:PAGE_SIZE]:
        absence = current if current and current.resultado == "inasistencia" else None
        turns.append({
            **_turn(detail, court, user),
            "falta_id": absence.id if absence else None,
            "evidencia": absence.evidencia if absence else None,
        })
    return {"turnos": turns, "hay_mas": len(rows) > PAGE_SIZE}


async def absence_report(
    db: AsyncSession,
    start: date,
    end: date,
    *,
    student: str = "",
    school: str = "",
    court_id: int | None = None,
    status: str = "vigente",
    offset: int = 0,
) -> dict[str, Any]:
    latest = latest_attendance()
    current = aliased(Attendance)
    most_recent_absence = (
        select(Attendance.detalle_id, func.max(Attendance.id).label("id"))
        .where(
            Attendance.resultado == "inasistencia",
            ~Attendance.evidencia.regexp_match(SEEDED_ATTENDANCE_EVIDENCE),
        )
        .group_by(Attendance.detalle_id)
        .subquery()
    )
    query = (
        select(DetallePermiso, Losa.nombre, User, Attendance, current, Trabajador)
        .select_from(DetallePermiso)
        .join(most_recent_absence, most_recent_absence.c.detalle_id == DetallePermiso.id_d)
        .join(Attendance, Attendance.id == most_recent_absence.c.id)
        .join(latest, latest.c.detalle_id == DetallePermiso.id_d)
        .join(current, current.id == latest.c.latest)
        .join(Permiso)
        .join(Losa)
        .join(User, User.id_u == Permiso.id_u)
        .join(Trabajador, Trabajador.id_t == Attendance.actor_id)
        .where(*_closed(start, end))
        .order_by(DetallePermiso.fecha.desc(), DetallePermiso.hora_inicio, DetallePermiso.id_d)
    )
    rows = (await db.execute(query)).all()
    courts = sorted({(detail.id_l, court) for detail, court, *_ in rows}, key=lambda item: item[1])
    codes = {user.codigo for detail, _, user, *_ in rows if court_id is None or detail.id_l == court_id}
    profiles, roster_available = {}, True
    if codes:
        try:
            async with db.begin_nested():
                profiles = await asyncio.wait_for(academic_profiles(codes, db=db), timeout=3)
        except (TimeoutError, httpx.HTTPError, ValueError, ProgrammingError):
            roster_available = False

    school_counts: Counter[str] = Counter()
    student_counts: Counter[tuple[str, str, str]] = Counter()
    schools: set[str] = set()
    report = []
    annulled = 0
    for detail, court, user, absence, last, operator in rows:
        if court_id is not None and detail.id_l != court_id:
            continue
        profile = profiles.get(user.codigo, {})
        name, school_name = profile.get("nombre"), profile.get("escuela")
        if school_name:
            schools.add(school_name)
        if school and school_name != school:
            continue
        if student and all(student.casefold() not in value.casefold() for value in (user.codigo, name or "")):
            continue
        is_current = absence.id == last.id
        if is_current:
            school_counts[school_name or "Sin escuela registrada"] += 1
            student_counts[(user.codigo, name or user.codigo, school_name or "Sin escuela registrada")] += 1
        else:
            annulled += 1
        row_status = "vigente" if is_current else "anulada"
        if status != "todas" and status != row_status:
            continue
        report.append({
            **_turn(detail, court, user),
            "falta_id": absence.id,
            "estado": row_status,
            "nombre": name,
            "escuela": school_name,
            "evidencia": absence.evidencia,
            "registrado": absence.registrado,
            "registrado_por": f"{operator.nombres} {operator.apellido_p} {operator.apellido_m}",
            "correccion": None if is_current else {
                "motivo": last.evidencia, "fecha": last.registrado, "actor_id": last.actor_id,
            },
        })
    return {
        "faltas": report[offset:offset + PAGE_SIZE],
        "hay_mas": len(report) > offset + PAGE_SIZE,
        "padron_disponible": roster_available,
        "escuelas": sorted(schools),
        "losas": [{"id": court_id, "nombre": court} for court_id, court in courts],
        "resumen": {
            "vigentes": school_counts.total(),
            "anuladas": annulled,
            "por_escuela": [{"escuela": key, "total": count} for key, count in school_counts.most_common()],
            "por_alumno": [
                {"codigo": code, "nombre": name, "escuela": school_name, "total": count}
                for (code, name, school_name), count in student_counts.most_common()
            ],
        },
    }
