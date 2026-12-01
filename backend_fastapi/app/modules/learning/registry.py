import asyncio
import hmac
import json
import logging
import platform
from functools import lru_cache
from hashlib import sha256
from importlib.metadata import version
from typing import Any
from uuid import UUID, uuid4

from skops import io
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AppError
from app.core.serialization import model_dict
from app.modules.learning.datasets import demo_samples, real_samples
from app.modules.learning.features import FEATURE_SCHEMA, SEED, Features
from app.modules.learning.models import ModelVersion
from app.modules.learning.schemas import Module
from app.modules.learning.training import fit

logger = logging.getLogger(__name__)
MODULES: tuple[Module, ...] = ("demanda", "anomalias", "inasistencia")
DEMAND_FEATURE_SCHEMA = "3"
ANOMALY_HISTORY = "historial_configurado"
TRUSTED_TYPES = (
    "sklearn.calibration._CalibratedClassifier",
    "sklearn.calibration._SigmoidCalibration",
    "sklearn.ensemble._hist_gradient_boosting.binning._BinMapper",
    "sklearn.ensemble._hist_gradient_boosting.predictor.TreePredictor",
    "sklearn.frozen._frozen.FrozenEstimator",
    "sklearn._loss._loss.CyHalfBinomialLoss",
    "sklearn._loss.loss.HalfBinomialLoss",
    "sklearn._loss.link.Interval",
    "sklearn._loss.link.LogitLink",
    "sklearn.metrics._dist_metrics.EuclideanDistance64",
    "sklearn.neighbors._kd_tree.KDTree",
    # Persisted only by our fitted forests. Database artifacts require a valid signature before loading.
    "sklearn.tree._tree.Tree",
)


def environment(feature_schema: str = FEATURE_SCHEMA) -> dict[str, str]:
    return {
        "schema_features": feature_schema,
        "semilla": str(SEED),
        "python": ".".join(platform.python_version_tuple()[:2]),
        **{package: version(package) for package in ("scikit-learn", "skops", "numpy", "scipy")},
    }


def metadata(model: ModelVersion) -> dict[str, Any]:
    return model_dict(model, exclude={"artefacto", "sha256", "firma"})


def sign(model: ModelVersion) -> str:
    key = (settings.ml_artifact_secret or settings.jwt_secret).encode()
    fields = {
        "version": str(model.version),
        "modulo": model.modulo,
        "modo": model.modo,
        "estado": model.estado,
        "algoritmo": model.algoritmo,
        "entorno": model.entorno,
        "evaluacion": model.evaluacion,
        "sha256": model.sha256,
    }
    payload = json.dumps(fields, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hmac.new(key, b"sirlod:ml-artifact:v1\0" + payload, sha256).hexdigest()


@lru_cache(maxsize=12)
def load_artifact(digest: str, artifact: bytes) -> Any:
    if len(artifact) > 32_000_000 or sha256(artifact).hexdigest() != digest:
        raise ValueError("Integridad de artefacto rechazada")
    return io.loads(artifact, trusted=list(TRUSTED_TYPES))


async def model_artifact(db: AsyncSession, model: ModelVersion) -> Any:
    schema = model.entorno.get("schema_features")
    supported = (FEATURE_SCHEMA, DEMAND_FEATURE_SCHEMA) if model.modulo == "demanda" else (FEATURE_SCHEMA,)
    if (
        schema is None
        or schema not in supported
        or model.entorno != environment(schema)
        or model.sha256 is None
        or model.firma is None
        or not hmac.compare_digest(model.firma, sign(model))
    ):
        return None
    artifact = await db.scalar(select(ModelVersion.artefacto).where(ModelVersion.version == model.version))
    if artifact is None:
        return None
    try:
        return await asyncio.to_thread(load_artifact, model.sha256, artifact)
    except Exception:
        logger.warning("Modelo %s ilegible. Reentrenamiento requerido.", model.version)
        return None


async def active_model(db: AsyncSession, module: Module) -> tuple[ModelVersion | None, Any]:
    model = await db.scalar(
        select(ModelVersion).where(
            ModelVersion.modulo == module,
            ModelVersion.activo.is_(True),
            ModelVersion.modo == "real",
            ModelVersion.estado == "evaluado",
        )
    )
    if model is None:
        return None, None
    estimator = await model_artifact(db, model)
    return (model, estimator) if estimator is not None else (None, None)


def example_history_model(model: ModelVersion) -> bool:
    return (
        settings.rf05_uses_example_history and model.modulo == "anomalias" and model.modo == "demo"
        and model.estado == "evaluado" and model.evaluacion.get("fuente") == ANOMALY_HISTORY
    )


async def anomaly_operational_model(db: AsyncSession) -> tuple[ModelVersion | None, Any]:
    if not settings.rf05_uses_example_history:
        return await active_model(db, "anomalias")
    candidates = (await db.scalars(
        select(ModelVersion).where(
            ModelVersion.modulo == "anomalias", ModelVersion.modo == "demo",
            ModelVersion.estado == "evaluado",
            ModelVersion.evaluacion["fuente"].as_string() == ANOMALY_HISTORY,
        ).order_by(ModelVersion.creado.desc(), ModelVersion.version.desc()).limit(8)
    )).all()
    for candidate in candidates:
        estimator = await model_artifact(db, candidate)
        if estimator is not None:
            return candidate, estimator
    return None, None


async def train(db: AsyncSession, module: Module, mode: str, *, history: bool = False) -> ModelVersion:
    if history and (module != "anomalias" or mode != "demo" or not settings.rf05_uses_example_history):
        raise AppError("El historial de ejemplo solo se entrena para RF-05 en su entorno de origen", 409)
    if settings.is_practice and mode == "real":
        raise AppError("El entrenamiento institucional requiere un historial de uso validado", 409)
    if mode not in {"real", "demo"}:
        raise ValueError("Modo de entrenamiento inválido")
    # Separate runs can train separate models; concurrent runs of the same type are rejected.
    lock_id = 670520 + MODULES.index(module) * 2 + int(mode == "demo")
    if not await db.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": lock_id}):
        raise AppError("Ya hay un entrenamiento en curso para este modelo y modo", 409)
    samples = demo_samples(module) if mode == "demo" and not history else await real_samples(db, module)
    result = await asyncio.to_thread(fit, module, samples)
    artifact = None
    digest = None
    if result.estimator is not None and ((mode == "demo" and not history) or result.status == "evaluado"):
        artifact = await asyncio.to_thread(io.dumps, result.estimator)
        digest = sha256(artifact).hexdigest()
        await asyncio.to_thread(load_artifact, digest, artifact)
    model = ModelVersion(
        version=uuid4(),
        modulo=module,
        modo=mode,
        estado=result.status,
        algoritmo=result.algorithm,
        entorno=environment(DEMAND_FEATURE_SCHEMA if module == "demanda" else FEATURE_SCHEMA),
        evaluacion={**result.metrics, **({"fuente": ANOMALY_HISTORY} if history else {})},
        artefacto=artifact,
        sha256=digest,
        activo=False,
    )
    if artifact is not None:
        model.firma = sign(model)
    db.add(model)
    await db.flush()
    return model


async def activate(db: AsyncSession, version_id: UUID) -> ModelVersion:
    if settings.is_practice:
        raise AppError("La activación requiere un modelo validado con historial institucional", 409)
    model = await db.get(ModelVersion, version_id)
    if model is None:
        raise AppError("Versión inexistente", 404)
    if model.modo != "real" or model.estado != "evaluado" or await model_artifact(db, model) is None:
        raise AppError("Solo se pueden activar versiones reales evaluadas y compatibles", 409)
    await db.execute(
        text("SELECT pg_advisory_xact_lock(:key)"), {"key": 670540 + MODULES.index(model.modulo)}
    )
    await db.execute(
        update(ModelVersion)
        .where(
            ModelVersion.modulo == model.modulo,
            ModelVersion.activo.is_(True),
            ModelVersion.version != version_id,
        )
        .values(activo=False)
    )
    await db.execute(update(ModelVersion).where(ModelVersion.version == version_id).values(activo=True))
    await db.refresh(model)
    return model


async def scores(estimator: Any, module: Module, features: list[Features]) -> list[float]:
    if not features:
        return []
    if module == "anomalias":
        values = await asyncio.to_thread(estimator.score_samples, features)
        return [-float(value) for value in values]
    values = await asyncio.to_thread(estimator.predict_proba, features)
    return [float(row[1]) for row in values]
