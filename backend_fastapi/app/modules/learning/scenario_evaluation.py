"""Reproducible RF-05 review scenarios scored by the stored demo model."""

from typing import Literal, Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.learning import registry
from app.modules.learning.anomaly_scenarios import scenario_history
from app.modules.learning.models import ModelVersion

Scenario = Literal["habitual", "acaparamiento"]


async def evaluate_scenario(db: AsyncSession, kind: Scenario, step: int) -> dict[str, Any]:
    history, week = scenario_history(kind, step)
    evidence = history.evidence(1, week)
    response: dict[str, Any] = {
        "tipo": kind,
        "paso": step,
        "modo": "demo",
        "titulo": "Entrenamiento semanal" if kind == "habitual" else "Acumulación de turnos",
        "descripcion": (
            "Un equipo entrena a la misma hora con una frecuencia similar a las semanas anteriores."
            if kind == "habitual"
            else "En una semana aumentan las solicitudes, los conflictos de horario y las cancelaciones "
            "en torno a una misma franja."
        ),
        "evidencia": evidence,
        "comparacion": [],
        "modelo": None,
        "version": None,
        "puntuacion": None,
        "umbral": None,
        "alerta": None,
        "motivo": "No hay una versión de evaluación compatible; la actividad de ejemplo se muestra sin clasificar.",
    }

    version = await db.scalar(
        select(ModelVersion)
        .where(
            ModelVersion.modulo == "anomalias",
            ModelVersion.modo == "demo",
            ModelVersion.estado == "evaluado",
            ModelVersion.sha256.is_not(None),
        )
        .order_by(ModelVersion.creado.desc())
        .limit(1)
    )
    if version is None:
        return response

    estimator = await registry.model_artifact(db, version)
    if estimator is None:
        response["motivo"] = "La versión de evaluación no es compatible; se requiere reentrenarla."
        return response

    try:
        score = (await registry.scores(estimator, "anomalias", [evidence["variables"]]))[0]
        validation = version.evaluacion.get("validacion", {})
        selected = validation.get(version.algoritmo or "", {})
        threshold = float(selected.get("umbral", version.evaluacion.get("umbral")))
    except (KeyError, TypeError, ValueError, IndexError):
        response["motivo"] = "La versión no conserva un umbral evaluado compatible; se requiere reentrenarla."
        return response

    flagged = score > threshold
    response.update(
        modelo=version.algoritmo,
        version=str(version.version),
        puntuacion=score,
        umbral=threshold,
        alerta=flagged,
        motivo=None,
        comparacion=[{
            "modelo": version.algoritmo,
            "puntuacion": score,
            "umbral": threshold,
            "alerta": flagged,
        }],
    )
    return response


def correction_example() -> dict[str, Any]:
    """A read-only teaching example; it does not modify institutional records."""
    return {
        "modo": "demo",
        "pasos": [
            {
                "titulo": "Primer hecho confirmado",
                "descripcion": "El primer expediente tiene una medida válida.",
                "infracciones_validas": 1,
                "segunda_anulada": False,
            },
            {
                "titulo": "Segundo hecho atribuido por error",
                "descripcion": "El administrador encuentra una referencia que no corresponde a la reserva.",
                "infracciones_validas": 2,
                "segunda_anulada": False,
            },
            {
                "titulo": "Corrección documentada",
                "descripcion": "La segunda medida se anula con motivo registrado; solo el primer hecho cuenta en adelante.",
                "infracciones_validas": 1,
                "segunda_anulada": True,
            },
        ],
        "auditoria": [{
            "accion": "anular_medida",
            "motivo": "La referencia del segundo hecho corresponde a otra reserva, según el acta de revisión.",
        }],
    }
