import re
from typing import Any

from sqlalchemy import func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError
from app.models import DetallePermiso, Losa, Permiso, Trabajador
from app.modules.learning import case_verification, discipline
from app.modules.learning.models import SEEDED_ATTENDANCE_EVIDENCE, Attendance, Incident


async def absence_source(db: AsyncSession, case: Incident) -> dict[str, Any] | None:
    if case.asistencia_id is None:
        return None
    row = (
        await db.execute(
            select(Attendance, DetallePermiso, Permiso, Losa.nombre, Trabajador)
            .select_from(Attendance)
            .join(DetallePermiso, DetallePermiso.id_d == Attendance.detalle_id)
            .join(Permiso, Permiso.id_p == DetallePermiso.id_p)
            .join(Losa, Losa.id_l == DetallePermiso.id_l)
            .join(Trabajador, Trabajador.id_t == Attendance.actor_id)
            .where(Attendance.id == case.asistencia_id, Permiso.id_u == case.usuario_id)
        )
    ).one_or_none()
    if row is None:
        return None

    absence, detail, permit, court, worker = row
    if re.fullmatch(SEEDED_ATTENDANCE_EVIDENCE, absence.evidencia):
        state = "referencia_historica"
    else:
        latest_id = await discipline.latest_verifiable_attendance_id(db, detail.id_d)
        current = discipline.is_current_absence(absence, permit, detail, case.usuario_id, latest_id)
        state = "vigente" if current else "no_vigente"
    return {
        "id": absence.id,
        "turno_id": detail.id_d,
        "permiso_id": permit.id_p,
        "permiso_estado": permit.estado,
        "losa": court,
        "fecha": detail.fecha,
        "hora_inicio": detail.hora_inicio,
        "hora_fin": detail.hora_fin,
        "registrado": absence.registrado,
        "registrado_por": f"{worker.nombres} {worker.apellido_p} {worker.apellido_m}".strip(),
        "rol_registrador": worker.rol,
        "registro": absence.evidencia,
        "vigencia": state,
        "tiene_documento": permit.id_arch is not None,
        "turno_concluido": case_verification.closed_turn(permit, detail),
    }


async def context_for_case(db: AsyncSession, incident_id: int) -> dict[str, Any]:
    case = await db.get(Incident, incident_id)
    if case is None:
        raise AppError("Incidente no encontrado", 404)
    earlier = (
        await db.execute(
            select(Incident.id, Incident.tipo, Incident.ocurrido, Incident.gravedad, func.count().over())
            .where(
                Incident.usuario_id == case.usuario_id,
                Incident.estado == "confirmado",
                tuple_(Incident.ocurrido, Incident.id) < (case.ocurrido, case.id),
            )
            .order_by(Incident.ocurrido.desc(), Incident.id.desc())
            .limit(5)
        )
    ).all()
    source = await db.get(Incident, case.alerta_id) if case.alerta_id is not None else None
    alert = (
        {"id": source.id, "ocurrido": source.ocurrido, "evidencia": source.evidencia}
        if source is not None and source.tipo == "anomalia" and source.usuario_id == case.usuario_id
        else None
    )
    verification = await case_verification.latest(db, case.id) if case.asistencia_id is not None else None
    absence = await absence_source(db, case)
    effects = {}
    if case.estado == "pendiente" and absence is not None and absence["vigencia"] == "vigente":
        automatic = await discipline.automatic_policy_ids(db)
        previous = earlier[0][4] if earlier else 0
        for severity in ("ordinaria", "grave"):
            rule = await discipline.applicable_rule(db, case, previous, preventive=False, severity=severity)
            if rule is not None and rule.id in automatic:
                effects[severity] = {"tipo": rule.medida, "horas": rule.maximo_horas, "norma_id": rule.id}
    return {
        "incidente_id": case.id,
        "verificacion": {
            "accion": verification.accion,
            "motivo": verification.motivo,
            "referencia": verification.datos.get("referencia"),
            "creado": verification.creado,
        } if verification is not None else None,
        "falta": absence,
        "efectos_confirmacion": effects,
        "alerta_origen": alert,
        "antecedentes_validos": earlier[0][4] if earlier else 0,
        "antecedentes": [
            {"id": key, "tipo": kind, "ocurrido": moment, "gravedad": severity}
            for key, kind, moment, severity, _ in earlier
        ],
    }
