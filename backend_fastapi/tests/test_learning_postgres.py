import asyncio
import os
from collections import Counter
from datetime import datetime, time, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.clock import LIMA, campus_now, utc_now
from app.core.config import settings
from app.core.database import get_db
from app.core.exceptions import AppError
from app.core.security import create_tokens, hash_password
from app.main import app
from app.modules.auth import login_throttle
from app.modules.learning import datasets, discipline, registry
from app.modules.learning.models import Attendance, Incident, Measure, ModelVersion, Prediction
from app.modules.permisos import service as booking
from app.modules.usuarios import service as students

PG = Path(__file__).resolve().parents[2] / "database" / "postgres"
PREFIX = "/api/aprendizaje"


def auth(user_id, role="Administrador", kind="trabajador"):
    token, _ = create_tokens({"id": user_id, "rol": role, "tipo": kind})
    return {"Authorization": f"Bearer {token}"}


ADMIN = auth(1)
SECURITY = auth(2, "Seguridad")
STUDENT = auth(1, "Alumno", "usuario")
OTHER = auth(2, "Alumno", "usuario")


@pytest.fixture
async def pg():
    url = os.environ.get("SIRLOD_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Configura SIRLOD_TEST_DATABASE_URL con una base PostgreSQL desechable")
    schema = f"learning_test_{uuid4().hex}"
    root = create_async_engine(url)
    async with root.begin() as conn:
        await conn.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)

    async def override_db():
        async with factory() as session:
            yield session

    try:
        async with engine.connect() as conn:
            raw = (await conn.get_raw_connection()).driver_connection
            files = [PG / "sistema_losa_schema.sql", *sorted((PG / "migrations").glob("*.sql"))]
            for file in [*files, PG / "migrations" / "20261122_learning.sql"]:
                await raw.execute(file.read_text(encoding="utf-8"))
            await raw.execute("""
                INSERT INTO users(codigo, password, rol) VALUES ('10000001','fixture','Alumno'),
                    ('10000002','fixture','Alumno');
                INSERT INTO trabajadores(dni,nombres,apellido_p,apellido_m,rol,email,password) VALUES
                    ('10000001','Admin','Test','Test','Administrador','admin@example.test','fixture'),
                    ('10000002','Guardia','Test','Test','Seguridad','guard@example.test','fixture');
                INSERT INTO disciplinas(nombre,estado) VALUES ('Fútbol','Activo'),('Tenis','Inactivo');
                INSERT INTO losas(nombre,numero_l,ubicacion,id_d,estado) VALUES
                    ('Losa uno','01','Prueba',1,'Disponible'),
                    ('Losa dos','02','Prueba',1,'Mantenimiento'),
                    ('Losa tres','03','Prueba',2,'Disponible');
                INSERT INTO configuracion_global VALUES (1,'00:00','23:59','06:00','22:00','09:00',3);
            """)
        app.dependency_overrides[get_db] = override_db
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            yield factory, client
    finally:
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()
        async with root.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        await root.dispose()


async def ok(client, method, path, data=None, headers=ADMIN):
    result = await client.request(method, PREFIX + path, headers=headers, json=data)
    assert result.is_success, (result.status_code, result.text)
    return result.json()


async def test_login_locks_only_the_browser_for_three_minutes(pg, monkeypatch):
    factory, browser = pg
    now = utc_now()
    monkeypatch.setattr(login_throttle, "utc_now", lambda: now)
    password = "fixture-login-password"
    hashed = await hash_password(password)
    async with factory.begin() as db:
        await db.execute(text("UPDATE users SET password = :hash WHERE id_u = 1"), {"hash": hashed})
        await db.execute(
            text("UPDATE trabajadores SET email = 'admin@example.com', password = :hash WHERE id_t = 1"),
            {"hash": hashed},
        )
    member_url = "/api/auth/login/usuario"
    admin_url = "/api/auth/login/trabajador"
    correct = {"codigo": "10000001", "password": password}
    wrong = {"codigo": "10000001", "password": "invalid-fixture-password"}

    assert (await browser.post(member_url, json=wrong)).status_code == 401
    assert browser.cookies.get(login_throttle.COOKIE)
    failures = await asyncio.gather(
        *(browser.post(member_url, json=wrong) for _ in range(2)),
        *(browser.post(admin_url, json={"email": "admin@example.com", "password": wrong["password"]})
          for _ in range(2)),
    )
    assert sorted(response.status_code for response in failures) == [401, 401, 401, 429]
    locked = next(response for response in failures if response.status_code == 429)
    assert locked.headers["Retry-After"] == "180"
    assert locked.json()["code"] == "LOGIN_RATE_LIMITED"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as other_browser:
        assert (await other_browser.post(member_url, json=correct)).status_code == 200
        for _ in range(4):
            assert (await other_browser.post(member_url, json=wrong)).status_code == 401
        assert (await other_browser.post(member_url, json=correct)).status_code == 200
        assert (await other_browser.post(member_url, json=wrong)).status_code == 401

    now += timedelta(seconds=179)
    still_locked = await browser.post(member_url, json=correct)
    assert still_locked.status_code == 429
    assert still_locked.headers["Retry-After"] == "1"
    now += timedelta(seconds=1)
    assert (await browser.post(member_url, json=correct)).status_code == 200


async def test_roster_sync_batches_and_does_not_modify_existing_accounts(pg, monkeypatch):
    factory, _ = pg
    records = [
        {"codigo": "10000001", "dni": "10000001", "rol": "Docente"},
        {"codigo": "PA2026001", "dni": "10000011", "rol": "Personal Administrativo"},
        {"codigo": "D2026001", "dni": "10000012", "rol": "Docente"},
        {"codigo": "D2026001", "dni": "10000012", "rol": "Docente"},
        {"codigo": "20260022", "rol": "Alumno"},
    ]

    async def roster(*, db):
        return records

    monkeypatch.setattr(students, "list_usuarios", roster)
    async with factory() as db:
        first = await students.load_users(db)
        second = await students.load_users(db)
        stored = dict((await db.execute(text("SELECT codigo,rol FROM users"))).all())
    counters = ("totalProcesados", "totalCreados", "totalExistentes", "totalErrores")
    assert tuple(first[key] for key in counters) == (5, 2, 2, 1)
    assert second["totalCreados"] == 0 and second["totalExistentes"] == 4
    assert stored["PA2026001"] == "PersonalAdministrativo"
    assert stored["10000001"] == "Alumno"


async def permit(factory, day, begins, ends, status="Aceptado", user=1):
    async with factory.begin() as db:
        await db.execute(
            text("""
            INSERT INTO permisos (id_u, tipo, duracion_t, estado, fecha_decision)
            VALUES (:user,'Normal',1,CAST(:status AS permisos_estado_enum),:confirmed)
        """),
            {"user": user, "status": status, "confirmed": datetime.combine(day, begins) - timedelta(days=1)},
        )
        return await db.scalar(
            text("""
            INSERT INTO detalle_permisos(id_p,id_l,fecha,hora_inicio,hora_fin,duracion)
            VALUES (currval(pg_get_serial_sequence('permisos','id_p')),1,:day,:begins,:ends,1)
            RETURNING id_d
        """),
            {"day": day, "begins": begins, "ends": ends},
        )


async def test_rf05_case_context_shows_verified_source_and_only_prior_valid_incidents(pg):
    factory, client = pg
    day = campus_now().date() - timedelta(days=1)
    moment = datetime.combine(day, time(10), LIMA)
    turn = await permit(factory, day, time(9), time(10))
    evidence = {"evidencia": "Parte 014 de Seguridad: el titular no se presentó al turno."}
    absence = await ok(client, "POST", f"/asistencias/{turn}", evidence, headers=SECURITY)
    case = await ok(client, "POST", f"/asistencias/{turn}/incidentes", {
        "falta_id": absence["id"], "referencia_hecho": "Parte 014 de Seguridad", **evidence,
    }, headers=SECURITY)
    async with factory.begin() as db:
        for ref, owner, state, offset in [
            ("previo", 1, "confirmado", -4), ("anulado", 1, "anulado", -3),
            ("descartado", 1, "descartado", -2), ("ajeno", 2, "confirmado", -1),
            ("posterior", 1, "confirmado", 1),
        ]:
            db.add(Incident(
                usuario_id=owner, tipo="otro", estado=state, referencia=ref, evidencia={},
                ocurrido=moment + timedelta(hours=offset),
            ))
        legacy = Attendance(
            detalle_id=turn, actor_id=2, resultado="inasistencia",
            evidencia=f"Control de garita · {day:%d/%m/%Y} · turno {turn}",
        )
        db.add(legacy)
        await db.flush()
        historical = Incident(
            usuario_id=1, tipo="inasistencia", estado="pendiente", referencia="historico-test",
            asistencia_id=legacy.id, ocurrido=moment, evidencia={"registro": legacy.evidencia},
        )
        db.add(historical)
        await db.flush()
        historical_id = historical.id

    path = f"/incidentes/{case['id']}/contexto"
    for denied in (STUDENT, SECURITY):
        assert (await client.get(PREFIX + path, headers=denied)).status_code == 403
    assert (await client.get(PREFIX + path)).status_code == 401
    context = await ok(client, "GET", path)
    assert context["antecedentes_validos"] == 1
    assert len(context["antecedentes"]) == 1
    assert context["antecedentes"][0]["tipo"] == "otro"
    assert context["falta"]["vigencia"] == "vigente"
    assert context["falta"]["turno_id"] == turn
    assert context["falta"]["losa"] == "Losa uno"
    assert context["falta"]["registro"] == evidence["evidencia"]

    old = await ok(client, "GET", f"/incidentes/{historical_id}/contexto")
    assert old["falta"]["vigencia"] == "referencia_historica"
    denied_confirmation = await client.post(
        PREFIX + f"/incidentes/{historical_id}/revision", headers=ADMIN,
        json={
            "decision": "confirmar", "motivo": "Cotejo del informe", "evidencia": "Parte de control revisado",
        },
    )
    assert denied_confirmation.status_code == 409
    result = await review(client, case)
    assert result["estado"] == "confirmado"


async def test_rf05_security_verification_unblocks_the_same_case_only_after_documenting_the_absence(pg):
    factory, client = pg
    day = campus_now().date() - timedelta(days=1)
    turn_id = await permit(factory, day, time(9), time(10))
    original_evidence = f"Control de garita · {day:%d/%m/%Y} · turno {turn_id}"
    async with factory.begin() as db:
        original = Attendance(
            detalle_id=turn_id, actor_id=2, resultado="inasistencia", evidencia=original_evidence,
        )
        db.add(original)
        await db.flush()
        original_id = original.id
        cases = [
            Incident(
                usuario_id=1, tipo="inasistencia", estado="pendiente", referencia=f"historico-rf05:{n}",
                asistencia_id=original_id, ocurrido=datetime.combine(day, time(10), LIMA),
                evidencia={"registro": original_evidence},
            )
            for n in range(2)
        ]
        db.add_all(cases)
        await db.flush()
        incident_id, duplicate_id = (case.id for case in cases)

    base = f"/incidentes/{incident_id}"
    request_body = {"motivo": "Cotejar el parte del turno con el registro de garita."}
    review_body = {"decision": "confirmar", "motivo": "Revisé el acta", "evidencia": "Acta de garita 014"}
    request_path = base + "/verificacion"
    answer_path = request_path + "/respuesta"
    queue_path = "/incidentes/verificaciones"
    rejected = await client.post(PREFIX + base + "/revision", headers=ADMIN, json=review_body)
    assert rejected.status_code == 409
    assert (await client.post(PREFIX + request_path, headers=STUDENT, json=request_body)).status_code == 403
    denied = await client.post(PREFIX + request_path, headers=SECURITY, json=request_body)
    assert denied.status_code == 403
    assert (await client.get(PREFIX + queue_path, headers=ADMIN)).status_code == 403
    assert (await client.get(PREFIX + queue_path, headers=STUDENT)).status_code == 403
    requested = await ok(client, "POST", request_path, request_body)
    repeated = await ok(client, "POST", request_path, request_body)
    assert repeated["id"] == requested["id"]
    pending = await ok(client, "GET", queue_path + f"?incidente={incident_id}", headers=SECURITY)
    assert [task["incidente_id"] for task in pending["solicitudes"]] == [incident_id]
    assert pending["solicitudes"][0]["turno_id"] == turn_id
    context = await ok(client, "GET", base + "/contexto")
    assert context["verificacion"]["accion"] == "solicitar_verificacion"
    assert context["falta"]["vigencia"] == "referencia_historica"

    negative = {
        "solicitud_id": requested["id"], "resultado": "no_acreditada",
        "referencia": "Archivo del turno de garita", "evidencia": "La copia disponible no acredita la falta.",
    }
    assert (await client.post(PREFIX + answer_path, headers=ADMIN, json=negative)).status_code == 403
    response = await ok(client, "POST", answer_path, negative, headers=SECURITY)
    assert response["accion"] == "inasistencia_no_acreditada"
    assert (await ok(client, "GET", queue_path, headers=SECURITY))["solicitudes"] == []
    rejected = await client.post(PREFIX + base + "/revision", headers=ADMIN, json=review_body)
    assert rejected.status_code == 409

    retry = await ok(client, "POST", request_path, {"motivo": "Revisar el acta original localizada."})
    positive = {
        "solicitud_id": retry["id"], "resultado": "acreditada",
        "referencia": "Acta de garita 014",
        "evidencia": "El acta acredita la ausencia del titular durante el turno.",
    }
    expired = {**positive, "solicitud_id": requested["id"]}
    assert (await client.post(PREFIX + answer_path, headers=SECURITY, json=expired)).status_code == 409
    unverified = {**positive, "evidencia": original_evidence}
    assert (await client.post(PREFIX + answer_path, headers=SECURITY, json=unverified)).status_code == 422
    completed = await ok(client, "POST", answer_path, positive, headers=SECURITY)
    assert completed["accion"] == "verificar_inasistencia"
    assert completed["datos"]["asistencia_anterior"] == original_id
    assert completed["datos"]["asistencia_id"] != original_id
    assert (await client.post(PREFIX + answer_path, headers=SECURITY, json=positive)).status_code == 409
    ready = await ok(client, "GET", base + "/contexto")
    assert ready["falta"]["vigencia"] == "vigente"
    assert ready["verificacion"]["referencia"] == positive["referencia"]
    assert ready["falta"]["registro"] == positive["evidencia"]
    async with factory() as db:
        assert (await db.get(Attendance, original_id)).evidencia == original_evidence
        assert (await db.get(Incident, incident_id)).estado == "pendiente"

    duplicate_base = f"/incidentes/{duplicate_id}/verificacion"
    duplicate = await ok(client, "POST", duplicate_base, request_body)
    refused = await client.post(
        PREFIX + duplicate_base + "/respuesta", headers=SECURITY,
        json={**positive, "solicitud_id": duplicate["id"]},
    )
    assert refused.status_code == 409 and str(incident_id) in refused.json()["message"]

    confirmed = await ok(client, "POST", base + "/revision", review_body)
    assert confirmed["id"] == incident_id and confirmed["estado"] == "confirmado"
    dossier = await ok(client, "GET", "/expedientes/1")
    assert dossier["infracciones_validas"] == 1


async def test_available_recommendations_auth_and_concurrent_booking(pg, monkeypatch):
    factory, client = pg
    today = campus_now().date()
    fixed_now = datetime.combine(today, time(10), LIMA)
    monkeypatch.setattr(booking, "campus_now", lambda: fixed_now)
    from app.modules.learning import service

    monkeypatch.setattr(service, "campus_now", lambda: fixed_now)

    async def roster(code, *, db):
        return {"rol": "Docente"}

    monkeypatch.setattr(booking, "get_usuario", roster)
    assert (await client.get(PREFIX + "/modelos")).status_code == 401
    assert (await client.get(PREFIX + "/modelos", headers=STUDENT)).status_code == 403
    assert (await client.get(PREFIX + "/modelos", headers=SECURITY)).status_code == 403
    assert (await client.get(PREFIX + "/modelos", headers=auth(999))).status_code == 403
    assert (await client.get(PREFIX + "/expedientes/2", headers=STUDENT)).status_code == 403
    assert (await client.get(PREFIX + "/asistencias", headers=STUDENT)).status_code == 403
    await permit(factory, today, time(10, 30), time(11, 30), "Pendiente")
    path = PREFIX + f"/ocupacion?fecha={today}"
    assert (await client.get(path)).status_code == 401
    assert (await client.get(path, headers=SECURITY)).status_code == 403
    assert (await client.get(path, headers=ADMIN)).status_code == 403
    for role in ("Alumno", "Docente", "PersonalAdministrativo"):
        response = await client.get(path, headers=auth(1, role, "usuario"))
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        slots = response.json()["turnos"]
        assert {slot["numero_l"] for slot in slots} == {"01"}
        assert {slot["hora_inicio"] for slot in slots if not slot["disponible"]} == {"10:00:00", "11:00:00"}
        assert all(slot["demanda"] is None and "usuario_id" not in slot for slot in slots)
    outside = await client.get(PREFIX + f"/ocupacion?fecha={today + timedelta(days=31)}", headers=STUDENT)
    assert outside.status_code == 422
    result = await ok(client, "GET", f"/recomendaciones?fecha={today}", headers=STUDENT)
    assert result["turnos"]
    assert {turn["id_l"] for turn in result["turnos"]} == {1}
    assert all(turn["hora_inicio"] >= "12:00:00" and turn["demanda"] is None for turn in result["turnos"])

    payload = {
        "tipo": "Normal",
        "duracion_t": 1,
        "detalles": [
            {"id_l": 1, "fecha": str(today), "hora_inicio": "13:00", "hora_fin": "14:00", "duracion": 1},
        ],
    }
    results = await asyncio.gather(
        *(client.post("/api/permisos/", json=payload, headers=actor) for actor in (STUDENT, OTHER))
    )
    assert sorted(response.status_code for response in results) == [201, 409]

    async def pupil(code, *, db):
        return {"rol": "Alumno", "año_academico": "1", "escuela": "Prueba", "codigo": code}

    async def roster_group(*, db):
        return [await pupil("10000001", db=db), await pupil("10000002", db=db)]

    monkeypatch.setattr(booking, "get_usuario", pupil)
    monkeypatch.setattr(booking, "list_usuarios", roster_group)
    group = await client.get(PREFIX + f"/recomendaciones?fecha={today}", headers=STUDENT)
    assert group.json()["code"] == "GROUP_DAILY_LIMIT"
    async with factory.begin() as db:
        await db.execute(text("INSERT INTO dias_bloqueados(fecha,motivo) VALUES (:d,'Prueba')"), {"d": today})
    blocked = await client.get(PREFIX + f"/recomendaciones?fecha={today}", headers=STUDENT)
    assert blocked.json()["code"] == "BLOCKED_DATE"
    assert (await ok(client, "GET", f"/ocupacion?fecha={today}", headers=STUDENT))["turnos"] == []


async def register(client, date_id):
    return await ok(
        client,
        "POST",
        f"/asistencias/{date_id}",
        {
            "evidencia": "Registro presencial de garita",
        },
        headers=SECURITY,
    )


async def test_dashboard_counts_observed_activity_and_previews_without_writes(pg):
    factory, client = pg
    today = campus_now().date()
    yesterday = today - timedelta(days=1)
    tomorrow = today + timedelta(days=1)
    completed = await permit(factory, yesterday, time(8), time(9))
    await permit(factory, yesterday, time(10), time(11))
    await permit(factory, yesterday, time(14), time(15), "Cancelado")
    await permit(factory, tomorrow, time(8), time(9))
    await register(client, completed)

    assert (await client.get(PREFIX + "/panel/demanda")).status_code == 401
    assert (await client.get(PREFIX + "/panel/anomalias", headers=STUDENT)).status_code == 403
    demand = await ok(client, "GET", f"/panel/demanda?fecha={tomorrow}")
    assert demand["por_hora"] == [{"clave": "08:00", "valor": 1}, {"clave": "10:00", "valor": 1}]
    assert demand["por_losa"] == [{"clave": "Losa uno", "valor": 2}]
    assert all(
        not slot["disponible"] for slot in demand["consulta"]["turnos"] if slot["hora_inicio"] == "08:00:00"
    )
    async with factory() as db:
        assert await db.scalar(select(func.count()).select_from(Prediction)) == 0

    risk = await ok(client, "GET", "/panel/inasistencia")
    assert {row["clave"]: row["valor"] for row in risk["por_resultado"]} == {
        "inasistencia": 1,
        "sin_verificar": 1,
        "pendiente": 1,
        "cancelado": 1,
    }
    anomalies = await ok(client, "GET", "/panel/anomalias")
    requests = {row["clave"]: row["valor"] for row in anomalies["por_solicitud"]}
    assert requests == {"Aceptado": 3, "Cancelado": 1}


async def new_case(client, detail_id, attendance_id):
    return await ok(
        client,
        "POST",
        f"/asistencias/{detail_id}/incidentes",
        {
            "falta_id": attendance_id,
            "referencia_hecho": "Acta de garita firmada",
            "evidencia": "Acta verificable de hechos",
        },
        SECURITY,
    )


async def review(client, case, decision="confirmar"):
    return await ok(
        client,
        "POST",
        f"/incidentes/{case['id']}/revision",
        {
            "decision": decision,
            "motivo": "Acta de revisión firmada",
            "evidencia": "Fuente independiente revisada",
        },
    )


async def policy(client, *, kind="inasistencia", measure="advertencia", hours=None, prior=0):
    return await ok(
        client,
        "POST",
        "/normas",
        {
            "tipo": kind,
            "gravedad": "ordinaria",
            "medida": measure,
            "minimo_previas": prior,
            "maximo_horas": hours,
            "fundamento": "Regla ficticia para prueba",
            "criterio": "Comprobación documental",
        },
    )


async def approve(client, rule):
    await ok(
        client,
        "POST",
        f"/normas/{rule['id']}/revision",
        {
            "vigente": True,
            "fundamento": "Referencia ficticia de pruebas",
        },
    )


def penalty(rule, hours=None):
    return {
        "norma_id": rule["id"],
        "horas": hours,
        "motivo": "Motivo individual revisado",
        "verificacion": "Criterio verificado con el expediente",
    }


async def test_rf05_automatic_restrictions_release_and_progression_use_authorized_rules(pg):
    factory, client = pg
    day = campus_now().date() - timedelta(days=6)
    turns = [await permit(factory, day + timedelta(days=n), time(8), time(9)) for n in range(6)]
    draft_preventive = await policy(client, measure="preventiva", hours=24)
    first = await new_case(client, turns[0], (await register(client, turns[0]))["id"])
    assert (await ok(client, "GET", "/mi-situacion", headers=STUDENT))["medidas"] == []
    assert (await client.get(PREFIX + "/restricciones", headers=STUDENT)).status_code == 403
    assert (await client.get(PREFIX + "/restricciones", headers=SECURITY)).status_code == 403

    async def enable(rule):
        await ok(client, "POST", f"/normas/{rule['id']}/revision", {
            "vigente": True, "automatica": True, "fundamento": "Aprobación institucional de prueba",
        })

    await enable(draft_preventive)
    initial = await policy(client)
    repeated = await policy(client, measure="suspension", hours=6, prior=1)
    await enable(initial)
    await enable(repeated)
    await review(client, first)
    history = await ok(client, "GET", "/expedientes/1")
    assert history["infracciones_validas"] == 1
    assert history["medidas"][0]["tipo"] == "advertencia"

    case = await new_case(client, turns[1], (await register(client, turns[1]))["id"])
    queue = "/restricciones?codigo=10000001"
    restricted = (await ok(client, "GET", queue))["registros"]
    assert len(restricted) == 1
    measure = restricted[0]["medida"]
    assert measure["tipo"] == "preventiva"
    duration = datetime.fromisoformat(measure["fin"]) - datetime.fromisoformat(measure["inicio"])
    assert duration == timedelta(hours=24)
    assert (await ok(client, "GET", "/restricciones?codigo=10000002"))["registros"] == []
    with pytest.raises(AppError, match="restricción vigente"):
        async with factory() as db:
            await discipline.check_reservation_access(db, 1)

    async with factory.begin() as db:
        legacy = await db.get(Measure, measure["id"])
        legacy.inicio = utc_now() - timedelta(hours=25)
        legacy.fin = utc_now() + timedelta(hours=3)
    assert (await ok(client, "GET", queue))["registros"] == []
    async with factory() as db:
        await discipline.check_reservation_access(db, 1)
    await review(client, case, decision="descartar")
    history = await ok(client, "GET", "/expedientes/1")
    assert history["infracciones_validas"] == 1
    assert next(m for m in history["medidas"] if m["id"] == measure["id"])["estado"] == "cumplida"

    case = await new_case(client, turns[2], (await register(client, turns[2]))["id"])
    pending = await ok(client, "GET", f"/incidentes/{case['id']}/contexto")
    assert pending["efectos_confirmacion"]["ordinaria"]["norma_id"] == repeated["id"]
    confirmed = await ok(client, "POST", f"/incidentes/{case['id']}/revision", {
        "decision": "confirmar", "motivo": "El parte vigente acredita la inasistencia del estudiante.",
    })
    assert confirmed["estado"] == "confirmado"
    current = (await ok(client, "GET", queue))["registros"]
    assert [item["medida"]["tipo"] for item in current] == ["suspension"]
    assert current[0]["medida"]["norma_id"] == repeated["id"]
    sanction = current[0]["medida"]["id"]
    appeal = await ok(client, "POST", f"/mi-situacion/{sanction}/descargos", {
        "texto": "El acta ubicada después de la revisión acredita un error en la identidad.",
    }, STUDENT)
    queued = await ok(client, "GET", queue + "&estado=descargos")
    assert queued["registros"][0]["descargo"]["id"] == appeal["id"]
    await ok(client, "POST", f"/descargos/{appeal['id']}/revision", {
        "texto": "Se corrigió el error después de cotejar el acta.", "accion": "anular",
    })
    assert (await ok(client, "GET", queue))["registros"] == []
    history = await ok(client, "GET", "/expedientes/1")
    assert history["infracciones_validas"] == 1
    assert any(
        decision["accion"] == "resolver_descargo" and decision["datos"]["resultado"] == "anular"
        for decision in history["decisiones"]
    )

    before_review = await new_case(client, turns[3], (await register(client, turns[3]))["id"])
    hold = (await ok(client, "GET", queue))["registros"][0]["medida"]
    appeal = await ok(client, "POST", f"/mi-situacion/{hold['id']}/descargos", {
        "texto": "Se solicita levantar la medida por la justificación revisada.",
    }, STUDENT)
    await ok(client, "POST", f"/descargos/{appeal['id']}/revision", {
        "texto": "Justificación contrastada y levantamiento autorizado.", "accion": "levantar",
    })
    assert (await ok(client, "GET", queue))["registros"] == []
    current_case = await ok(client, "GET", f"/incidentes/{before_review['id']}/contexto")
    assert current_case["antecedentes_validos"] == 1
    case = await new_case(client, turns[4], (await register(client, turns[4]))["id"])
    await review(client, case, decision="descartar")
    assert (await ok(client, "GET", queue))["registros"] == []
    history = await ok(client, "GET", "/expedientes/1")
    assert any(m["incidente_id"] == case["id"] and m["estado"] == "levantada" for m in history["medidas"])


async def test_rf05_scheduled_scan_requires_the_platform_secret(pg, monkeypatch):
    _, client = pg
    path = PREFIX + "/anomalias/analisis-programado"
    monkeypatch.setattr(settings, "cron_secret", "local-test-token-" + "9" * 32)
    assert (await client.get(path)).status_code == 401
    assert (await client.get(path, headers=ADMIN)).status_code == 401
    response = await client.get(path, headers={"Authorization": f"Bearer {settings.cron_secret}"})
    assert response.status_code == 200
    assert response.json()["disponible"] is False
    assert response.json()["alertas"] == 0


async def test_attendance_restriction_expiry_and_unjust_penalty_correction(pg):
    factory, client = pg
    today = campus_now().date()
    future = await permit(factory, today + timedelta(days=1), time(8), time(9))
    old = [await permit(factory, today - timedelta(days=offset), time(8), time(9)) for offset in (5, 4, 3)]
    cancelled = await permit(factory, today - timedelta(days=6), time(8), time(9), "Cancelado")
    turns = (await ok(client, "GET", "/asistencias?codigo=10000001", headers=SECURITY))["turnos"]
    assert {turn["detalle_id"]: turn["falta_id"] for turn in turns} == dict.fromkeys(old)
    for detail in (future, cancelled):
        fail = await client.post(
            PREFIX + f"/asistencias/{detail}",
            headers=SECURITY,
            json={
                "resultado": "inasistencia",
                "evidencia": "Planilla comprobada",
            },
        )
        assert fail.status_code == 409
    same = await asyncio.gather(register(client, old[0]), register(client, old[0]))
    assert same[0]["id"] == same[1]["id"]
    presence = [same[0], await register(client, old[1]), await register(client, old[2])]
    turns = (await ok(client, "GET", "/asistencias", headers=SECURITY))["turnos"]
    assert next(turn for turn in turns if turn["detalle_id"] == old[0])["falta_id"] == same[0]["id"]
    cases = [
        await new_case(client, detail, result["id"])
        for detail, result in zip(old, presence, strict=True)
    ]
    preventive = await policy(client, measure="preventiva", hours=2)
    case_path = f"/incidentes/{cases[0]['id']}/medidas"
    draft = await client.post(PREFIX + case_path, headers=ADMIN, json=penalty(preventive, 1))
    assert draft.status_code == 409
    await approve(client, preventive)
    measure = await ok(client, "POST", case_path, penalty(preventive, 1))
    assert (await client.get(PREFIX + f"/recomendaciones?fecha={today}", headers=STUDENT)).json()["code"] == (
        "RESERVATION_RESTRICTED"
    )
    situation = await ok(client, "GET", "/mi-situacion", headers=STUDENT)
    assert len(situation["medidas"]) == 1 and situation["infracciones_validas"] == 0
    private_url = f"/mi-situacion/{measure['id']}/descargos"
    assert (
        await client.post(PREFIX + private_url, headers=OTHER, json={"texto": "Descargo de otra persona"})
    ).status_code == 404
    appeal = await ok(client, "POST", private_url, {"texto": "Solicito contrastar la evidencia"}, STUDENT)
    await ok(
        client, "POST", f"/descargos/{appeal['id']}/revision", {"texto": "Revisión administrativa efectuada"}
    )
    async with factory.begin() as db:
        previous = await db.get(Measure, measure["id"])
        previous.inicio = utc_now() - timedelta(hours=2)
        previous.fin = utc_now() - timedelta(hours=1)
    assert (await ok(client, "GET", "/mi-situacion", headers=STUDENT))["medidas"][0]["estado"] == "cumplida"
    async with factory() as db:
        await discipline.check_reservation_access(db, 1)

    warning = await policy(client)
    await approve(client, warning)
    for case in cases[:2]:
        await review(client, case)
        warning_result = await ok(client, "POST", f"/incidentes/{case['id']}/medidas", penalty(warning))
    await ok(
        client,
        "POST",
        f"/medidas/{warning_result['id']}/revision",
        {
            "decision": "anular",
            "motivo": "Se comprobó un error en la segunda acta",
        },
    )
    await ok(
        client, "POST", f"/asistencias/{old[1]}/anular/{presence[1]['id']}",
        {"motivo": "El acta posterior comprueba el error"}, SECURITY,
    )
    history = await ok(client, "GET", "/expedientes/1")
    assert history["infracciones_validas"] == 1
    assert any(m["estado"] == "anulada" for m in history["medidas"])
    assert any(d["accion"] == "anular" for d in history["decisiones"])
    assert all(
        m["estado"] != "anulada"
        for m in (await ok(client, "GET", "/mi-situacion", headers=STUDENT))["medidas"]
    )

    await review(client, cases[2])
    actual_rule = await policy(client, measure="suspension", hours=6, prior=1)
    excessive_rule = await policy(client, measure="suspension", hours=12, prior=2)
    await approve(client, actual_rule)
    await approve(client, excessive_rule)
    third_path = f"/incidentes/{cases[2]['id']}/medidas"
    assert (
        await client.post(PREFIX + third_path, headers=ADMIN, json=penalty(excessive_rule, 2))
    ).status_code == 409
    suspension = await ok(client, "POST", third_path, penalty(actual_rule, 2))
    await ok(
        client,
        "POST",
        f"/medidas/{suspension['id']}/revision",
        {
            "decision": "levantar",
            "motivo": "Revisión concluyó y autoriza el levantamiento",
        },
    )
    assert (await ok(client, "GET", "/expedientes/1"))["infracciones_validas"] == 2
    async with factory() as db:
        rows = await datasets.no_show_samples(db)
        assert Counter(row.label for row in rows) == {1: 2}
        await discipline.check_reservation_access(db, 1)


async def test_absences_report_registers_only_verified_faults_and_preserves_corrections(pg, monkeypatch):
    factory, client = pg
    service_date = campus_now().date() - timedelta(days=2)
    target = await permit(factory, service_date, time(8), time(9))
    undocumented = await permit(factory, service_date, time(9), time(10), user=2)
    historic = await permit(factory, service_date, time(10), time(11), user=2)
    seeded = await permit(factory, service_date, time(11), time(12))
    monkeypatch.setattr(settings, "unheval_source", "postgresql")
    monkeypatch.setattr(settings, "unheval_postgres_view", "vista_usuario")
    async with factory.begin() as db:
        await db.execute(text("""
            CREATE VIEW vista_usuario AS
            SELECT * FROM (VALUES ('10000001', 'Lucía Ramos', 'Ingeniería'),
                                 ('10000002', 'Diego Ruiz', 'Derecho'))
                AS datos(codigo, nombre_completo, escuela)
        """))
        await db.execute(
            text("""
                INSERT INTO ml_asistencias(detalle_id, actor_id, resultado, evidencia)
                VALUES (:historic, 2, 'asistio', 'Planilla histórica firmada'),
                       (:seeded, 2, 'inasistencia', :seeded_evidence)
            """),
            {
                "historic": historic,
                "seeded": seeded,
                "seeded_evidence": f"Control de garita · {service_date:%d/%m/%Y} · turno {seeded}",
            },
        )

    path = PREFIX + f"/asistencias/{target}"
    data = {"evidencia": "Verificación personal en el acceso"}
    assert (await client.post(path, json=data)).status_code == 401
    for actor in (ADMIN, STUDENT):
        assert (await client.post(path, headers=actor, json=data)).status_code == 403
    for result in ("asistio", "sin_verificar"):
        rejected = await client.post(path, headers=SECURITY, json={**data, "resultado": result})
        assert rejected.status_code == 422
    assert (await client.get(PREFIX + "/asistencias", headers=ADMIN)).status_code == 403
    assert (await client.get(PREFIX + "/inasistencias", headers=SECURITY)).status_code == 403
    assert (await client.get(PREFIX + "/inasistencias", headers=STUDENT)).status_code == 403
    assert not (await ok(client, "GET", "/inasistencias"))["faltas"]

    record = await register(client, target)
    assert (await client.post(path, headers=SECURITY, json=data)).status_code == 409
    response = await ok(client, "GET", "/inasistencias?escuela=Ingenier%C3%ADa&alumno=Ramos&losa=1")
    assert response["padron_disponible"]
    assert {row["detalle_id"] for row in response["faltas"]} == {target}
    entry, = response["faltas"]
    assert (entry["nombre"], entry["escuela"], entry["registrado_por"]) == (
        "Lucía Ramos", "Ingeniería", "Guardia Test Test",
    )
    assert response["resumen"]["por_escuela"] == [{"escuela": "Ingeniería", "total": 1}]
    assert response["resumen"]["por_alumno"][0]["total"] == 1
    assert not (await ok(client, "GET", "/inasistencias?escuela=Derecho"))["faltas"]
    turns = (await ok(client, "GET", "/asistencias", headers=SECURITY))["turnos"]
    assert {row["detalle_id"] for row in turns} == {target, undocumented, seeded}

    no_admin_link = await client.post(PREFIX + "/incidentes", headers=ADMIN, json={
        "usuario_id": 1, "asistencia_id": record["id"], "evidencia": "Falta documentada en garita",
    })
    assert no_admin_link.status_code == 403
    wrong_turn = await client.post(
        PREFIX + f"/asistencias/{undocumented}/incidentes",
        headers=SECURITY,
        json={
            "falta_id": record["id"],
            "referencia_hecho": "Acta de garita 01",
            "evidencia": "Acta revisada en garita",
        },
    )
    assert wrong_turn.status_code == 409
    other = await ok(client, "POST", f"/asistencias/{undocumented}/incidentes", {
        "referencia_hecho": "Acta de garita 02", "evidencia": "Daño constatado mediante acta",
    }, SECURITY)
    assert other["tipo"] == "otro" and other["usuario_id"] == 2

    undo = f"/asistencias/{target}/anular/{record['id']}"
    reason = {"motivo": "Se comprobó un error en el registro de turno"}
    assert (await client.post(PREFIX + undo, headers=ADMIN, json=reason)).status_code == 403
    await ok(client, "POST", undo, reason, SECURITY)
    assert (await client.post(PREFIX + undo, headers=SECURITY, json=reason)).status_code == 409
    assert not (await ok(client, "GET", "/inasistencias"))["faltas"]
    audit = await ok(client, "GET", "/inasistencias?estado=anulada")
    assert audit["resumen"]["vigentes"] == 0 and audit["resumen"]["anuladas"] == 1
    entry, = audit["faltas"]
    assert entry["falta_id"] == record["id"] and entry["correccion"]["motivo"] == reason["motivo"]
    async with factory() as db:
        samples = await datasets.no_show_samples(db)
        assert Counter(row.label for row in samples) == {0: 1}


async def test_registry_demo_isolation_and_no_show_fallback(pg):
    factory, client = pg
    async with factory.begin() as db:
        insufficient = await registry.train(db, "inasistencia", "real")
        demo = await registry.train(db, "inasistencia", "demo")
        assert insufficient.estado == "insuficiente" and demo.estado == "evaluado"
        demo_version = demo.version
    result = await ok(client, "GET", "/demo/inasistencia")
    assert result["modo"] == "demo" and len(result["muestras"]) == 56
    assert len({row["fecha"] for row in result["muestras"]}) == 2
    assert {row["objetivo"] for row in result["muestras"]} == {0, 1}
    assert all(row["cuenta"].startswith("C-") and 0 <= row["puntuacion"] <= 1 for row in result["muestras"])
    assert 0 <= result["umbrales"]["umbral_medio"] < result["umbrales"]["umbral_alto"] <= 1
    assert (await client.post(PREFIX + f"/modelos/{demo_version}/activar", headers=ADMIN)).status_code == 409
    async with factory.begin() as db:
        stored = await db.get(ModelVersion, demo_version)
        stored.evaluacion = {**stored.evaluacion, "umbral_alto": 0}
    assert (await client.get(PREFIX + "/demo/inasistencia", headers=ADMIN)).status_code == 409
    future = await permit(factory, campus_now().date() + timedelta(days=1), time(8), time(9))
    assert (await ok(client, "POST", f"/riesgo/{future}"))["disponible"] is False
    assert (await ok(client, "POST", "/anomalias"))["disponible"] is False
    async with factory() as db:
        assert await db.scalar(select(func.count()).select_from(Attendance)) == 0
        assert await db.scalar(select(func.count()).select_from(Incident)) == 0
        assert await db.scalar(select(func.count()).select_from(Prediction)) == 0
        assert await db.scalar(select(func.count()).select_from(ModelVersion).where(ModelVersion.activo)) == 0


async def test_real_extraction_activation_and_operational_predictions(pg):
    factory, client = pg
    today = campus_now().date()
    async with factory.begin() as db:
        await db.execute(
            text("""
            INSERT INTO users(codigo,password,rol)
            SELECT 'test' || n,'fixture','Alumno' FROM generate_series(3,24) n
        """)
        )
        await db.execute(
            text("""
            WITH history AS (
                SELECT 100 + i*24 + h AS id, 3 + (i*5+h)%22 AS owner,
                       CAST(:today AS date) - i AS day, h AS hour
                FROM generate_series(1,135) i CROSS JOIN generate_series(6,21) h
                WHERE h >= 16 OR (i*13+h*7)%19 < 2
            ), bookings AS (
                INSERT INTO permisos(id_p,id_u,tipo,duracion_t,estado,fecha_creacion,fecha_decision)
                SELECT id,owner,'Especial',1,'Aceptado', day - (1 + hour%5) + time '10:00',
                       day - (1 + hour%5) + time '15:00' FROM history RETURNING id_p
            ), slots AS (
                INSERT INTO detalle_permisos(id_d,id_p,id_l,fecha,hora_inicio,hora_fin,duracion)
                SELECT id,id,1,day,make_time(hour,0,0),make_time(hour+1,0,0),1
                FROM history JOIN bookings ON id_p=id RETURNING id_d
            )
            INSERT INTO ml_asistencias(detalle_id,actor_id,resultado,evidencia,registrado)
            SELECT id,2,
                   CASE WHEN (hour >= 19 AND (id/24)%5 <> 0) OR (id/24)%17 = 0
                        THEN 'inasistencia' ELSE 'asistio' END,
                   'Planilla de prueba por turno', (day + time '23:01') AT TIME ZONE 'America/Lima'
            FROM history JOIN slots ON id_d=id
        """),
            {"today": today},
        )
        await db.execute(
            text("""
            INSERT INTO ml_intentos(usuario_id,resultado,franja,ocurrido)
            SELECT u, CASE WHEN i%3 = 0 THEN 'SCHEDULE_CONFLICT' ELSE 'registrado' END,
                   (i%4)::text,
                   date_trunc('week', CURRENT_TIMESTAMP) - w*interval '7 days' + interval '2 days'
            FROM generate_series(3,24) u CROSS JOIN generate_series(2,23) w
            CROSS JOIN LATERAL generate_series(1, 2 + (u+w)%8) i
        """)
        )
        await db.execute(
            text("""
            INSERT INTO ml_intentos(usuario_id,resultado,franja,ocurrido)
            SELECT 1,'SCHEDULE_CONFLICT','misma-franja',
                   date_trunc('week', CURRENT_TIMESTAMP) - interval '4 days'
            FROM generate_series(1,350)
        """)
        )

    versions = {}
    for module in registry.MODULES:
        async with factory.begin() as db:
            result = await registry.train(db, module, "real")
            assert result.estado == "evaluado", (module, result.evaluacion)
            versions[module] = result.version
        await ok(client, "POST", f"/modelos/{versions[module]}/activar")
    next_day = today + timedelta(days=1)
    upcoming = await permit(factory, next_day, time(19), time(20))
    preview = await ok(client, "GET", f"/ocupacion?fecha={next_day}", headers=STUDENT)
    assert preview["turnos"] and all(slot["fuente"] == "modelo_real" for slot in preview["turnos"])
    assert not next(slot for slot in preview["turnos"] if slot["hora_inicio"] == "19:00:00")["disponible"]
    async with factory() as db:
        assert await db.scalar(select(func.count(Prediction.id))) == 0
    demand = await ok(client, "POST", f"/demanda?fecha={next_day}")
    assert preview == demand
    assert demand["turnos"] and all(s["fuente"] == "modelo_real" for s in demand["turnos"])
    output = await ok(client, "POST", f"/riesgo/{upcoming}")
    assert output["disponible"] and 0 <= output["riesgo"] <= 1
    await ok(client, "POST", "/riesgo")
    alert_scan = await ok(client, "POST", "/anomalias")
    assert alert_scan["disponible"] and alert_scan["alertas"] > 0
    assert (await ok(client, "POST", "/anomalias"))["alertas"] == 0
    alerts = (await ok(client, "GET", "/incidentes?estado=pendiente"))["incidentes"]
    alert = alerts[0]
    assert alert["tipo"] == "anomalia" and "puntuacion" in alert["evidencia"]
    confirm = await client.post(
        PREFIX + f"/incidentes/{alert['id']}/revision",
        headers=ADMIN,
        json={
            "decision": "confirmar",
            "motivo": "Se revisó el comportamiento",
            "evidencia": "Solo puntuación del modelo",
        },
    )
    assert confirm.status_code == 409
    if len(alerts) >= 2:
        derived = await ok(
            client,
            "POST",
            "/incidentes",
            {
                "usuario_id": alerts[1]["usuario_id"],
                "alerta_id": alerts[1]["id"],
                "referencia_hecho": "Acta independiente de prueba 42",
                "evidencia": "Verificación ajena al puntaje",
            },
        )
        assert derived["tipo"] == "otro" and derived["estado"] == "pendiente"
    await review(client, alert, "descartar")
    async with factory() as db:
        assert await db.scalar(select(func.count()).select_from(Prediction)) > 0
        assert await db.scalar(select(func.count()).select_from(Measure)) == 0
        assert (await db.get(Incident, alert["id"])).estado == "descartado"
