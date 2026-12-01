import re
from datetime import datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import LIMA, utc_now
from app.core.exceptions import AppError
from app.models import DetallePermiso, Losa, Permiso, User
from app.modules.learning import absences, discipline
from app.modules.learning.models import SEEDED_ATTENDANCE_EVIDENCE, Attendance, Decision, Incident
from app.modules.learning.schemas import VerificationResponseIn
from app.modules.learning.service import attendance_context

REQUESTED = "solicitar_verificacion"
VERIFIED = "verificar_inasistencia"
UNSUBSTANTIATED = "inasistencia_no_acreditada"
ACTIONS = (REQUESTED, VERIFIED, UNSUBSTANTIATED)


async def latest(db: AsyncSession, incident_id: int) -> Decision | None:
    return await db.scalar(
        select(Decision)
        .where(Decision.incidente_id == incident_id, Decision.accion.in_(ACTIONS))
        .order_by(Decision.id.desc())
        .limit(1)
    )


def closed_turn(permit: Permiso, detail: DetallePermiso) -> bool:
    return permit.estado == "Aceptado" and datetime.combine(detail.fecha, detail.hora_fin, LIMA) <= utc_now()


async def linked_turn(
    db: AsyncSession, case: Incident,
) -> tuple[Attendance, DetallePermiso, Permiso]:
    if case.tipo != "inasistencia" or case.estado != "pendiente" or case.asistencia_id is None:
        raise AppError("La verificación corresponde a un incidente de inasistencia pendiente", 409)
    absence = await db.get(Attendance, case.asistencia_id)
    if absence is None:
        raise AppError("El incidente no tiene un registro de turno asociado", 409)
    detail, permit, _ = await attendance_context(db, absence.detalle_id, lock=True)
    if permit.id_u != case.usuario_id:
        raise AppError("El turno ya no corresponde al titular del incidente", 409)
    return absence, detail, permit


async def request_review(db: AsyncSession, incident_id: int, motive: str, actor_id: int) -> Decision:
    case = await discipline.get_case(db, incident_id)
    absence, detail, permit = await linked_turn(db, case)
    if not closed_turn(permit, detail):
        raise AppError("Solo se puede verificar un turno aceptado que ya concluyó", 409)
    current_id = await discipline.latest_verifiable_attendance_id(db, detail.id_d)
    if discipline.is_current_absence(absence, permit, detail, case.usuario_id, current_id):
        raise AppError("El incidente ya tiene una inasistencia vigente para revisar", 409)
    previous = await latest(db, incident_id)
    if previous is not None and previous.accion == REQUESTED:
        return previous
    event = Decision(incidente_id=incident_id, actor_id=actor_id, accion=REQUESTED, motivo=motive, datos={})
    db.add(event)
    await db.flush()
    return event


async def queue(db: AsyncSession, offset: int, case_id: int | None) -> dict[str, Any]:
    last = (
        select(Decision.incidente_id, func.max(Decision.id).label("id"))
        .where(Decision.accion.in_(ACTIONS))
        .group_by(Decision.incidente_id)
        .subquery()
    )
    query = (
        select(
            Incident.id.label("incidente_id"), Permiso.id_p.label("permiso_id"),
            DetallePermiso.id_d.label("turno_id"), User.codigo, Losa.nombre.label("losa"),
            DetallePermiso.fecha, DetallePermiso.hora_inicio, DetallePermiso.hora_fin,
            Decision.id.label("solicitud_id"), Decision.motivo, Decision.creado,
        )
        .select_from(Incident)
        .join(last, last.c.incidente_id == Incident.id)
        .join(Decision, Decision.id == last.c.id)
        .join(Attendance, Attendance.id == Incident.asistencia_id)
        .join(DetallePermiso, DetallePermiso.id_d == Attendance.detalle_id)
        .join(Permiso, Permiso.id_p == DetallePermiso.id_p)
        .join(User, User.id_u == Incident.usuario_id)
        .join(Losa, Losa.id_l == DetallePermiso.id_l)
        .where(
            Decision.accion == REQUESTED, Incident.estado == "pendiente", Permiso.id_u == Incident.usuario_id,
        )
        .order_by(Decision.creado, Decision.id)
        .offset(offset)
        .limit(51)
    )
    if case_id is not None:
        query = query.where(Incident.id == case_id)
    rows = (await db.execute(query)).mappings().all()
    return {"solicitudes": [dict(row) for row in rows[:50]], "hay_mas": len(rows) > 50}


async def answer(
    db: AsyncSession, incident_id: int, payload: VerificationResponseIn, actor_id: int,
) -> Decision:
    case = await discipline.get_case(db, incident_id)
    old, detail, permit = await linked_turn(db, case)
    request = await latest(db, incident_id)
    if request is None or request.id != payload.solicitud_id or request.accion != REQUESTED:
        raise AppError("La solicitud ya se resolvió o cambió. Actualiza la bandeja.", 409)
    submitted = (payload.referencia, payload.evidencia)
    if any(re.fullmatch(SEEDED_ATTENDANCE_EVIDENCE, value) for value in submitted):
        raise AppError("Indica la fuente y el resultado de la verificación del turno", 422)
    verified = payload.resultado == "acreditada"
    data = {"solicitud_id": request.id, "referencia": payload.referencia, "asistencia_anterior": old.id}
    if verified:
        if not closed_turn(permit, detail):
            raise AppError("El permiso ya no está aceptado o el turno aún no concluye", 409)
        current_id = await discipline.latest_verifiable_attendance_id(db, detail.id_d)
        current = await db.get(Attendance, current_id) if current_id is not None else None
        if current is None or current.resultado != "inasistencia":
            current = await absences.record(db, detail.id_d, payload.evidencia, actor_id)
        reference = f"inasistencia:{current.id}"
        duplicate = await db.scalar(
            select(Incident.id).where(
                Incident.id != case.id,
                or_(Incident.asistencia_id == current.id, Incident.referencia == reference),
            ).limit(1)
        )
        if duplicate is not None:
            raise AppError(f"La inasistencia vigente ya está vinculada al expediente #{duplicate}", 409)
        data.update({"asistencia_id": current.id, "referencia_anterior": case.referencia})
        case.asistencia_id = current.id
        case.referencia = reference
    event = Decision(
        incidente_id=case.id, actor_id=actor_id,
        accion=VERIFIED if verified else UNSUBSTANTIATED, motivo=payload.evidencia, datos=data,
    )
    db.add(event)
    await db.flush()
    if verified:
        await discipline.apply_automatic_rule(
            db, case, actor_id, "Restricción preventiva por inasistencia verificada",
            payload.evidencia, preventive=True,
        )
    return event
