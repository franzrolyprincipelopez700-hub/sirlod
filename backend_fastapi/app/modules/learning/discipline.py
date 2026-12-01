import re
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any

from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.core.clock import LIMA, utc_now
from app.core.config import settings
from app.core.exceptions import AppError
from app.core.security import CurrentUser
from app.core.serialization import model_dict
from app.models import DetallePermiso, Permiso, Trabajador, User
from app.modules.learning.models import (
    SEEDED_ATTENDANCE_EVIDENCE,
    Appeal,
    Attendance,
    Decision,
    Incident,
    Measure,
    Policy,
)
from app.modules.learning.schemas import (
    MAX_PREVENTIVE_HOURS,
    AppealResolutionIn,
    IncidentIn,
    MeasureIn,
    PolicyIn,
    ReviewIn,
)


async def staff(db: AsyncSession, actor: CurrentUser, *, admin: bool = True) -> None:
    if actor.tipo != "trabajador" or (admin and actor.rol != "Administrador"):
        raise AppError("No autorizado", 403)
    worker = await db.get(Trabajador, actor.id)
    if worker is None or worker.estado != "Activo" or worker.rol != actor.rol:
        raise AppError("No autorizado", 403)


async def lock_user(db: AsyncSession, user_id: int) -> User:
    user = await db.scalar(
        select(User).where(User.id_u == user_id).with_for_update().execution_options(populate_existing=True)
    )
    if user is None:
        raise AppError("Usuario no encontrado", 404)
    return user


def effective_end(measure: Measure) -> datetime | None:
    if measure.tipo == "preventiva" and measure.fin is not None:
        return min(measure.fin, measure.inicio + timedelta(hours=MAX_PREVENTIVE_HOURS))
    return measure.fin


def active_restriction(now: datetime) -> tuple[ColumnElement[bool], ...]:
    return (
        Measure.estado == "confirmada",
        Measure.tipo.in_(("preventiva", "suspension")),
        Measure.inicio <= now,
        Measure.fin > now,
        or_(Measure.tipo != "preventiva", Measure.inicio > now - timedelta(hours=MAX_PREVENTIVE_HOURS)),
    )


async def check_reservation_access(db: AsyncSession, user_id: int, *, lock: bool = False) -> None:
    user = await lock_user(db, user_id) if lock else await db.get(User, user_id)
    if user is None or user.estado != "Activo":
        raise AppError("Cuenta inactiva o no disponible", 403)
    now = utc_now()
    active = await db.scalar(
        select(Measure.id)
        .join(Incident)
        .where(
            Incident.usuario_id == user_id,
            *active_restriction(now),
        )
        .limit(1)
    )
    if active is not None:
        raise AppError(
            "Hay una restricción vigente. Revisa Mi situación para ver el motivo y presentar un descargo.",
            403,
            "RESERVATION_RESTRICTED",
        )


def measure_status(measure: Measure, now: datetime) -> str:
    if measure.estado != "confirmada":
        return measure.estado
    if measure.inicio > now:
        return "pendiente"
    end = effective_end(measure)
    if end is not None and end <= now:
        return "cumplida"
    return "confirmada"


def measure_view(measure: Measure, now: datetime) -> dict[str, Any]:
    return {**model_dict(measure), "estado": measure_status(measure, now), "fin": effective_end(measure)}


async def history(db: AsyncSession, user_id: int, *, audit: bool = False) -> dict[str, Any]:
    incident_filter = [Incident.usuario_id == user_id]
    if not audit:
        incident_filter.append(Incident.estado == "confirmado")
    incidents = (
        await db.scalars(select(Incident).where(*incident_filter).order_by(Incident.ocurrido, Incident.id))
    ).all()
    measure_filter = [Incident.usuario_id == user_id]
    if not audit:
        measure_filter.append(Measure.estado != "anulada")
    measures = (
        await db.scalars(
            select(Measure).join(Incident).where(*measure_filter).order_by(Measure.inicio, Measure.id)
        )
    ).all()
    appeals = (
        await db.scalars(
            select(Appeal).where(Appeal.medida_id.in_([m.id for m in measures])).order_by(Appeal.id.desc())
        )
    ).all()
    decisions = (
        (
            await db.scalars(
                select(Decision).join(Incident).where(Incident.usuario_id == user_id).order_by(Decision.id)
            )
        ).all()
        if audit
        else []
    )
    now = utc_now()
    return {
        "infracciones_validas": sum(i.estado == "confirmado" for i in incidents),
        "incidentes": [model_dict(i) for i in incidents] if audit else [],
        "medidas": [measure_view(m, now) for m in measures],
        "descargos": [model_dict(a) for a in appeals],
        "decisiones": [model_dict(d) for d in decisions],
    }


async def get_case(db: AsyncSession, incident_id: int) -> Incident:
    case = await db.get(Incident, incident_id)
    if case is None:
        raise AppError("Incidente no encontrado", 404)
    await lock_user(db, case.usuario_id)
    await db.refresh(case, with_for_update=True)
    return case


async def latest_verifiable_attendance_id(db: AsyncSession, detail_id: int) -> int | None:
    latest: int | None = await db.scalar(
        select(func.max(Attendance.id)).where(
            Attendance.detalle_id == detail_id,
            ~Attendance.evidencia.regexp_match(SEEDED_ATTENDANCE_EVIDENCE),
        )
    )
    return latest


def is_current_absence(
    attendance: Attendance, permit: Permiso, detail: DetallePermiso, user_id: int, latest_id: int | None,
) -> bool:
    return (
        permit.id_u == user_id
        and permit.estado == "Aceptado"
        and latest_id == attendance.id
        and attendance.resultado == "inasistencia"
        and datetime.combine(detail.fecha, detail.hora_fin, LIMA) <= utc_now()
    )


async def evidence_is_current(db: AsyncSession, attendance_id: int, user_id: int) -> Attendance:
    # Lock the parent permit used by attendance writes and cancellation, then re-read the last record.
    attendance = await db.get(Attendance, attendance_id)
    if attendance is None:
        raise AppError("Registro de asistencia inexistente", 404)
    pair = (
        await db.execute(
            select(Permiso, DetallePermiso)
            .join(DetallePermiso)
            .where(DetallePermiso.id_d == attendance.detalle_id)
            .with_for_update(of=Permiso)
        )
    ).one_or_none()
    latest = await latest_verifiable_attendance_id(db, attendance.detalle_id)
    if pair is None or not is_current_absence(attendance, *pair, user_id, latest):
        raise AppError("Se requiere una inasistencia vigente, verificable y del mismo usuario", 409)
    return attendance


async def historical_for_review(
    db: AsyncSession, case: Incident, *, lock: bool = False,
) -> Attendance | None:
    if case.asistencia_id is None:
        return None
    attendance = await db.get(Attendance, case.asistencia_id)
    if attendance is None or not re.fullmatch(SEEDED_ATTENDANCE_EVIDENCE, attendance.evidencia):
        return None
    statement = (
        select(Permiso, DetallePermiso).join(DetallePermiso)
        .where(DetallePermiso.id_d == attendance.detalle_id)
    )
    if lock:
        statement = statement.with_for_update(of=Permiso)
    row = (await db.execute(statement)).one_or_none()
    if row is None:
        return None
    permit, detail = row
    recorded = await latest_verifiable_attendance_id(db, detail.id_d)
    current = is_current_absence(attendance, permit, detail, case.usuario_id, attendance.id)
    if recorded is not None or not current:
        return None
    return attendance


async def create_case(db: AsyncSession, payload: IncidentIn, actor: int) -> Incident:
    await lock_user(db, payload.usuario_id)
    alert = None
    if payload.alerta_id is not None:
        alert = await db.get(Incident, payload.alerta_id, with_for_update=True)
        if (
            alert is None
            or alert.tipo != "anomalia"
            or alert.estado != "pendiente"
            or alert.usuario_id != payload.usuario_id
        ):
            raise AppError("La alerta debe estar pendiente y corresponder al mismo usuario", 409)
    now = utc_now()
    happened = payload.ocurrido or now
    if happened.tzinfo is None or happened > now:
        raise AppError("Indica una fecha pasada o actual con zona horaria", 422)
    identifier = " ".join((payload.referencia_hecho or "").casefold().split())
    reference = f"manual:{payload.usuario_id}:{sha256(identifier.encode()).hexdigest()}"
    kind = "otro"
    if payload.asistencia_id is not None:
        attendance = await evidence_is_current(db, payload.asistencia_id, payload.usuario_id)
        detail = await db.get(DetallePermiso, attendance.detalle_id)
        assert detail is not None
        happened = datetime.combine(detail.fecha, detail.hora_fin, LIMA)
        reference = f"inasistencia:{attendance.id}"
        kind = "inasistencia"
    if await db.scalar(select(Incident.id).where(Incident.referencia == reference)) is not None:
        raise AppError("La evidencia ya está asociada a un incidente de este usuario", 409)
    case = Incident(
        usuario_id=payload.usuario_id,
        tipo=kind,
        estado="pendiente",
        referencia=reference,
        asistencia_id=payload.asistencia_id,
        alerta_id=payload.alerta_id,
        ocurrido=happened,
        evidencia={"registro": payload.evidencia, "referencia": payload.referencia_hecho},
    )
    db.add(case)
    await db.flush()
    db.add(Decision(incidente_id=case.id, actor_id=actor, accion="registrar", motivo=payload.evidencia))
    if alert is not None:
        alert.estado = "derivado"
        db.add(
            Decision(
                incidente_id=alert.id,
                actor_id=actor,
                accion="derivar",
                motivo=payload.evidencia,
                datos={"incidente_id": case.id},
            )
        )
    return case


async def review_case(db: AsyncSession, case: Incident, payload: ReviewIn, actor: int) -> None:
    next_state = {"confirmar": "confirmado", "descartar": "descartado", "anular": "anulado"}[payload.decision]
    evidence = payload.evidencia
    if payload.decision == "anular":
        if case.estado != "confirmado":
            raise AppError("Solo se puede anular una infracción confirmada", 409)
        measures = (await db.scalars(select(Measure).where(Measure.incidente_id == case.id))).all()
        for measure in measures:
            if measure.estado != "anulada":
                measure.estado = "anulada"
                db.add(
                    Decision(
                        incidente_id=case.id,
                        actor_id=actor,
                        accion="anular_medida",
                        motivo=payload.motivo,
                        datos={"medida_id": measure.id},
                    )
                )
    elif case.estado != "pendiente":
        raise AppError("La alerta o incidente ya fue revisado", 409)

    if payload.decision == "confirmar":
        if case.tipo == "anomalia":
            raise AppError("Se requiere el incidente documentado asociado a la alerta", 409)
        if case.asistencia_id is not None:
            historical = await historical_for_review(db, case, lock=True)
            if historical is not None:
                if not evidence and not settings.rf05_uses_example_history:
                    raise AppError("Indica la fuente documental que confirma la inasistencia histórica", 422)
                case.evidencia = {**case.evidencia, "revision_del_registro_historico": True}
                evidence = evidence or historical.evidencia
            else:
                attendance = await evidence_is_current(db, case.asistencia_id, case.usuario_id)
                evidence = evidence or attendance.evidencia
        if not evidence:
            raise AppError("Indica qué evidencia objetiva respalda el hecho", 422)
        case.gravedad = payload.gravedad
    if payload.decision in ("confirmar", "descartar"):
        now = utc_now()
        for measure in (
            await db.scalars(
                select(Measure).where(
                    Measure.incidente_id == case.id,
                    Measure.tipo == "preventiva",
                    *active_restriction(now),
                )
            )
        ).all():
            measure.estado = "levantada"
            db.add(
                Decision(
                    incidente_id=case.id,
                    actor_id=actor,
                    accion="levantar_medida",
                    motivo=payload.motivo,
                    datos={"medida_id": measure.id},
                )
            )
    case.estado = next_state
    db.add(
        Decision(
            incidente_id=case.id,
            actor_id=actor,
            accion=payload.decision,
            motivo=payload.motivo,
            datos={
                "evidencia": evidence, "gravedad": case.gravedad, "asistencia_id": case.asistencia_id,
            },
        )
    )
    if payload.decision == "confirmar":
        await apply_automatic_rule(
            db, case, actor, payload.motivo, evidence or payload.motivo, preventive=False,
        )


async def confirm_alert(db: AsyncSession, case: Incident, payload: ReviewIn, actor: int) -> Incident:
    if not payload.evidencia:
        raise AppError("Describe qué hecho comprobaste y qué registros lo respaldan", 422)
    if not payload.hecho_verificado:
        raise AppError("Confirma que verificaste el hecho contra una fuente distinta del puntaje", 409)
    incident = await create_case(db, IncidentIn(
        usuario_id=case.usuario_id, ocurrido=case.ocurrido, alerta_id=case.id,
        referencia_hecho=f"Revisión de alerta #{case.id}", evidencia=payload.evidencia,
    ), actor)
    await review_case(db, incident, payload, actor)
    return incident


async def create_policy(db: AsyncSession, payload: PolicyIn, actor: int) -> Policy:
    rule = Policy(**payload.model_dump(), autor_id=actor, vigente=False)
    db.add(rule)
    await db.flush()
    db.add(Decision(norma_id=rule.id, actor_id=actor, accion="redactar_norma", motivo=rule.fundamento))
    return rule


async def approve_policy(
    db: AsyncSession, rule_id: int, enabled: bool, legal_ref: str, actor: int, *, automatic: bool = False,
) -> None:
    await db.execute(text("SELECT pg_advisory_xact_lock(670511)"))
    rule = await db.get(Policy, rule_id, with_for_update=True)
    if rule is None:
        raise AppError("Regla no encontrada", 404)
    if rule.vigente == enabled or (enabled and rule.aprobada is not None):
        raise AppError("Crea una nueva versión para volver a habilitar una regla retirada", 409)
    if enabled:
        if automatic and rule.tipo != "inasistencia":
            raise AppError("La aplicación automática requiere un criterio verificable de inasistencia", 422)
        other = await db.scalar(
            select(Policy.id)
            .where(
                Policy.id != rule.id,
                Policy.vigente.is_(True),
                Policy.tipo == rule.tipo,
                Policy.gravedad == rule.gravedad,
                (Policy.medida == "preventiva") == (rule.medida == "preventiva"),
                Policy.minimo_previas == rule.minimo_previas,
            )
            .limit(1)
        )
        if other is not None:
            raise AppError("Retira primero la regla vigente para ese nivel", 409)
        rule.aprobacion = legal_ref
        rule.aprobada = utc_now()
        rule.aprobador_id = actor
    rule.vigente = enabled
    db.add(
        Decision(
            norma_id=rule.id,
            actor_id=actor,
            accion="aprobar_norma" if enabled else "retirar_norma",
            motivo=legal_ref,
            datos={"automatica": enabled and automatic},
        )
    )


async def prior_infractions(db: AsyncSession, case: Incident) -> int:
    return await db.scalar(
        select(func.count()).select_from(Incident).where(
            Incident.usuario_id == case.usuario_id,
            Incident.estado == "confirmado",
            (Incident.ocurrido < case.ocurrido)
            | ((Incident.ocurrido == case.ocurrido) & (Incident.id < case.id)),
        )
    ) or 0


async def applicable_rule(
    db: AsyncSession, case: Incident, previous: int, *,
    preventive: bool, severity: str | None = None,
) -> Policy | None:
    return await db.scalar(
        select(Policy).where(
            Policy.vigente.is_(True),
            Policy.tipo == case.tipo,
            Policy.gravedad == (severity or case.gravedad or "ordinaria"),
            (Policy.medida == "preventiva") == preventive,
            Policy.minimo_previas <= previous,
        ).order_by(Policy.minimo_previas.desc()).limit(1)
    )


async def automatic_policy_ids(db: AsyncSession) -> set[int]:
    return set(await db.scalars(
        select(Policy.id).join(Decision, Decision.norma_id == Policy.id).where(
            Policy.vigente.is_(True), Decision.accion == "aprobar_norma",
            Decision.datos["automatica"].as_boolean().is_(True),
        )
    ))


async def apply_automatic_rule(
    db: AsyncSession, case: Incident, actor: int, motive: str, evidence: str, *, preventive: bool,
) -> None:
    if case.tipo != "inasistencia" or case.asistencia_id is None:
        return
    await db.execute(text("SELECT pg_advisory_xact_lock(670511)"))
    previous = await prior_infractions(db, case)
    rule = await applicable_rule(db, case, previous, preventive=preventive)
    if rule is None or rule.id not in await automatic_policy_ids(db):
        return
    await db.refresh(rule, with_for_update=True)
    if not rule.vigente:
        return
    prior = await db.scalar(select(Measure.id).where(
        Measure.incidente_id == case.id, (Measure.tipo == "preventiva") == preventive,
    ).limit(1))
    if prior is not None:
        return
    hours = rule.maximo_horas
    if preventive and hours is not None:
        hours = min(hours, MAX_PREVENTIVE_HOURS)
    await impose(
        db, case, MeasureIn(norma_id=rule.id, horas=hours, motivo=motive, verificacion=evidence),
        actor, automatic=True,
    )


async def impose(
    db: AsyncSession, case: Incident, payload: MeasureIn, actor: int, *, automatic: bool = False,
) -> Measure:
    rule = await db.get(Policy, payload.norma_id, with_for_update=True)
    if rule is None or not rule.vigente:
        raise AppError("Se necesita una regla institucional vigente y aprobada", 409)
    preventive = rule.medida == "preventiva"
    if rule.tipo != case.tipo or case.estado != ("pendiente" if preventive else "confirmado"):
        raise AppError("La regla no es aplicable al tipo o estado de este incidente", 409)
    if rule.gravedad != (case.gravedad or "ordinaria"):
        raise AppError("La regla no corresponde a la gravedad registrada", 409)
    if case.asistencia_id is not None:
        historical = (
            await historical_for_review(db, case, lock=True)
            if not preventive and case.evidencia.get("revision_del_registro_historico") is True
            else None
        )
        if historical is None:
            await evidence_is_current(db, case.asistencia_id, case.usuario_id)
    if case.tipo == "otro" and preventive:
        raise AppError("La prevención exige un hecho verificable mediante un registro de asistencia", 409)

    previous = await prior_infractions(db, case)
    applicable = await applicable_rule(db, case, previous, preventive=preventive)
    if applicable is None or applicable.id != rule.id:
        raise AppError("La regla no corresponde al nivel de reincidencia válida", 409)

    prior = await db.scalar(
        select(Measure.id)
        .where(
            Measure.incidente_id == case.id,
            (Measure.tipo == "preventiva") == preventive,
            Measure.estado != "anulada",
        )
        .limit(1)
    )
    if prior is not None:
        raise AppError("Este incidente ya tiene una medida del mismo tipo", 409)
    if rule.maximo_horas is None:
        if payload.horas is not None:
            raise AppError("La advertencia no tiene duración", 422)
    elif payload.horas is None or payload.horas > rule.maximo_horas:
        raise AppError("La duración excede la regla autorizada o falta indicar horas", 422)

    if preventive and payload.horas is not None and payload.horas > MAX_PREVENTIVE_HOURS:
        raise AppError("La restricción preventiva puede durar hasta 24 horas", 422)
    now = utc_now()
    try:
        end = now + timedelta(hours=payload.horas) if payload.horas else None
    except OverflowError as exc:
        raise AppError("La fecha de fin excede el rango representable", 422) from exc
    if not preventive:
        prior_measures = (
            await db.scalars(
                select(Measure).where(
                    Measure.incidente_id == case.id,
                    Measure.tipo == "preventiva",
                    *active_restriction(now),
                )
            )
        ).all()
        for item in prior_measures:
            item.estado = "levantada"
            db.add(
                Decision(
                    incidente_id=case.id,
                    actor_id=actor,
                    accion="levantar_medida",
                    motivo=payload.motivo,
                    datos={"medida_id": item.id, "razon": "resolucion_del_incidente"},
                )
            )
    measure = Measure(
        incidente_id=case.id,
        norma_id=rule.id,
        actor_id=actor,
        tipo=rule.medida,
        estado="confirmada",
        motivo=payload.motivo,
        inicio=now,
        fin=end,
    )
    db.add(measure)
    await db.flush()
    db.add(
        Decision(
            incidente_id=case.id,
            actor_id=actor,
            accion="aplicar_medida",
            motivo=payload.motivo,
            datos={
                "medida_id": measure.id,
                "norma_id": rule.id,
                "automatica": automatic,
                "previas_en_decision": previous,
                "verificacion": payload.verificacion,
                "criterio": rule.criterio,
                "referencia_normativa": rule.aprobacion,
            },
        )
    )
    return measure


async def review_measure(
    db: AsyncSession, measure_id: int, decision: str, reason: str, actor: int
) -> Measure:
    measure = await db.get(Measure, measure_id)
    if measure is None:
        raise AppError("Medida no encontrada", 404)
    case = await get_case(db, measure.incidente_id)
    await db.refresh(measure, with_for_update=True)
    if measure.estado == "anulada" or (
        decision == "levantar" and measure_status(measure, utc_now()) != "confirmada"
    ):
        raise AppError("La medida se encuentra resuelta", 409)
    if decision == "anular" and measure.tipo != "preventiva":
        await review_case(db, case, ReviewIn(decision="anular", motivo=reason, evidencia=reason), actor)
    else:
        measure.estado = "anulada" if decision == "anular" else "levantada"
        db.add(
            Decision(
                incidente_id=case.id,
                actor_id=actor,
                accion=f"{decision}_medida",
                motivo=reason,
                datos={"medida_id": measure.id},
            )
        )
    return measure


async def submit_appeal(db: AsyncSession, owner: int, measure_id: int, message: str) -> Appeal:
    await lock_user(db, owner)
    measure = await db.scalar(
        select(Measure)
        .join(Incident)
        .where(
            Measure.id == measure_id,
            Incident.usuario_id == owner,
            Measure.estado != "anulada",
        )
    )
    if measure is None:
        raise AppError("Medida no encontrada", 404)
    existing = await db.scalar(
        select(Appeal.id).where(Appeal.medida_id == measure_id, Appeal.revisado.is_(None))
    )
    if existing is not None:
        raise AppError("Ya hay un descargo pendiente de revisión", 409)
    appeal = Appeal(medida_id=measure_id, usuario_id=owner, texto=message)
    db.add(appeal)
    await db.flush()
    return appeal


async def resolve_appeal(db: AsyncSession, appeal_id: int, payload: AppealResolutionIn, actor: int) -> None:
    appeal = await db.get(Appeal, appeal_id)
    if appeal is None:
        raise AppError("Descargo no encontrado", 404)
    await lock_user(db, appeal.usuario_id)
    await db.refresh(appeal, with_for_update=True)
    if appeal.revisado is not None:
        raise AppError("El descargo ya fue revisado", 409)
    measure = await db.get(Measure, appeal.medida_id)
    assert measure is not None
    if payload.accion != "resolver":
        await review_measure(db, measure.id, payload.accion, payload.texto, actor)
    appeal.decision = payload.texto
    appeal.revisor_id = actor
    appeal.revisado = utc_now()
    db.add(
        Decision(
            incidente_id=measure.incidente_id,
            actor_id=actor,
            accion="resolver_descargo",
            motivo=payload.texto,
            datos={"descargo_id": appeal.id, "resultado": payload.accion},
        )
    )
