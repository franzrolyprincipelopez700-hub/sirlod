import asyncio
from collections import defaultdict
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError
from app.core.security import hash_password, verify_password
from app.integrations.unheval import get_usuario, list_usuarios
from app.models import User

_BATCH_SIZE = 250
_HASH_CONCURRENCY = 4


def _role(value: object) -> str:
    role = str(value or "").strip().casefold()
    return {
        "docente": "Docente",
        "personaladministrativo": "PersonalAdministrativo",
        "personal administrativo": "PersonalAdministrativo",
    }.get(role, "Alumno")


def _role_stats() -> dict[str, Any]:
    return {"procesados": 0, "creados": 0, "existentes": 0, "errores": 0, "detalles": []}


async def load_users(db: AsyncSession) -> dict[str, Any]:
    records = await list_usuarios(db=db)
    roles: dict[str, dict[str, Any]] = defaultdict(_role_stats)
    candidates: dict[str, str] = {}
    for record in records:
        role = _role(record.get("rol"))
        stats = roles[role]
        stats["procesados"] += 1
        code = str(record.get("codigo") or "").strip()
        if not code or not record.get("dni") or len(code) > 15:
            stats["errores"] += 1
            stats["detalles"].append({
                "codigo": code or None, "error": "Campos faltantes o código inválido",
            })
        elif code in candidates:
            stats["existentes"] += 1
        else:
            candidates[code] = role

    hash_slots = asyncio.Semaphore(_HASH_CONCURRENCY)

    async def initial_password(code: str) -> str:
        async with hash_slots:
            return await hash_password(code)

    codes = sorted(candidates)
    for offset in range(0, len(codes), _BATCH_SIZE):
        batch = codes[offset : offset + _BATCH_SIZE]
        existing = set((await db.scalars(select(User.codigo).where(User.codigo.in_(batch)))).all())
        missing = [code for code in batch if code not in existing]
        created: set[str] = set()
        if missing:
            hashes = await asyncio.gather(*(initial_password(code) for code in missing))
            rows = [
                {"codigo": code, "password": hashed, "rol": candidates[code], "estado": "Activo"}
                for code, hashed in zip(missing, hashes, strict=True)
            ]
            inserted = await db.scalars(
                insert(User).values(rows).on_conflict_do_nothing(index_elements=[User.codigo]).returning(User.codigo)
            )
            created = set(inserted.all())
        for code in batch:
            roles[candidates[code]]["creados" if code in created else "existentes"] += 1
        await db.commit()

    return {
        "totalProcesados": len(records),
        "totalCreados": sum(stats["creados"] for stats in roles.values()),
        "totalExistentes": sum(stats["existentes"] for stats in roles.values()),
        "totalErrores": sum(stats["errores"] for stats in roles.values()),
        "roles": dict(roles),
        "erroresDetalles": [error for stats in roles.values() for error in stats["detalles"]],
    }


async def set_status(db: AsyncSession, codigo: str, estado: str) -> dict[str, str]:
    user = await db.scalar(select(User).where(User.codigo == codigo))
    if user is None:
        raise AppError("Usuario no encontrado", 404)
    user.estado = estado
    await db.commit()
    return {"codigo": codigo, "nuevoEstado": estado}


async def list_all(db: AsyncSession) -> list[dict[str, Any]]:
    users = (await db.scalars(select(User).order_by(User.id_u))).all()
    if not users:
        return []

    try:
        # La API académica es opcional para este listado. No debe bloquear la
        # navegación administrativa cuando el proxy UNHEVAL está apagado.
        external = await asyncio.wait_for(list_usuarios(db=db), timeout=1.0)
        by_code = {str(item.get("codigo")): item for item in external}
    except (TimeoutError, httpx.HTTPError, ValueError):
        by_code = {}
    return [
        {
            "id_u": user.id_u,
            "codigo": user.codigo,
            "rol": user.rol,
            "estado": user.estado,
            "nombre_completo": by_code.get(user.codigo, {}).get("nombre_completo", "-"),
            "escuela": by_code.get(user.codigo, {}).get("escuela", "-"),
        }
        for user in users
    ]


async def get_one(db: AsyncSession, user_id: int) -> dict[str, Any]:
    user = await db.get(User, user_id)
    if user is None:
        raise AppError("Usuario no encontrado", 404)
    result = {"id_u": user.id_u, "codigo": user.codigo, "rol": user.rol, "estado": user.estado}
    external = await get_usuario(user.codigo, db=db)
    if external:
        result.update(
            nombre_completo=external.get("nombre_completo", "-"),
            nombres=external.get("nombres") or external.get("nombre_completo") or "-",
            apellido_p=external.get("apellido_p", ""),
            apellido_m=external.get("apellido_m", ""),
            email=external.get("email", "-"),
            escuela=external.get("escuela", "-"),
            dni=external.get("dni", "-"),
        )
    else:
        result.update(nombre_completo="-", email="-", escuela="-", dni="-")
    return result


async def change_password(db: AsyncSession, user_id: int, current: str, new: str) -> None:
    user = await db.get(User, user_id)
    if user is None:
        raise AppError("Usuario no encontrado", 404)
    if not await verify_password(current, user.password):
        raise AppError("La contraseña actual es incorrecta", 400)
    user.password = await hash_password(new)
    await db.commit()
