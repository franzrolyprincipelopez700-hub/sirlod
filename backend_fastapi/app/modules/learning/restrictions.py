from typing import Any, Literal

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utc_now
from app.core.serialization import model_dict
from app.models import User
from app.modules.learning.discipline import active_restriction, measure_view
from app.modules.learning.models import Appeal, Incident, Measure

PAGE_SIZE = 30
RestrictionFilter = Literal["todas", "activas", "descargos"]


async def list_restrictions(
    db: AsyncSession, code: str, state: RestrictionFilter, offset: int,
) -> dict[str, Any]:
    now = utc_now()
    active = and_(*active_restriction(now))
    pending = Appeal.id.is_not(None)
    filters = {"todas": or_(active, pending), "activas": active, "descargos": pending}
    query = (
        select(Measure, Incident.usuario_id, User.codigo, Appeal)
        .join(Incident, Incident.id == Measure.incidente_id)
        .join(User, User.id_u == Incident.usuario_id)
        .outerjoin(Appeal, and_(Appeal.medida_id == Measure.id, Appeal.revisado.is_(None)))
        .where(filters[state])
        .order_by(pending.desc(), Measure.inicio.desc(), Measure.id.desc())
        .offset(offset)
        .limit(PAGE_SIZE + 1)
    )
    if code:
        query = query.where(User.codigo.contains(code, autoescape=True))
    rows = (await db.execute(query)).all()
    return {
        "registros": [
            {
                "medida": measure_view(measure, now), "usuario_id": owner, "codigo": code,
                "descargo": model_dict(appeal) if appeal is not None else None,
            }
            for measure, owner, code, appeal in rows[:PAGE_SIZE]
        ],
        "hay_mas": len(rows) > PAGE_SIZE,
    }
