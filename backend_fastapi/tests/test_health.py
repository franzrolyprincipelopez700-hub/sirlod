from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from app.core.security import create_tokens
from app.main import app
from app.modules.permisos import service as permisos


def test_health() -> None:
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "OK"


def test_management_and_other_profiles_require_authorization() -> None:
    member, _ = create_tokens({"id": 1, "tipo": "usuario", "rol": "Alumno"})
    member_headers = {"Authorization": f"Bearer {member}"}
    with TestClient(app) as client:
        assert client.get("/api/users/").status_code == 401
        assert client.get("/api/trabajadores/").status_code == 401
        assert client.get("/api/reniec/00000001").status_code == 401
        assert client.delete("/api/losas/1", headers=member_headers).status_code == 403
        assert client.delete("/api/disciplinas/1", headers=member_headers).status_code == 403
        assert client.delete("/api/dias-bloqueados/1", headers=member_headers).status_code == 403
        assert client.get("/api/users/2", headers=member_headers).status_code == 403
        assert client.get("/api/trabajadores/1", headers=member_headers).status_code == 403


def test_permission_endpoints_return_validation_errors_for_invalid_input() -> None:
    member, _ = create_tokens({"id": 1, "tipo": "usuario", "rol": "Alumno"})
    admin, _ = create_tokens({"id": 1, "tipo": "trabajador", "rol": "Administrador"})

    with TestClient(app) as client:
        for path, token in (("/api/permisos/", member), ("/api/permisos/trabajador", admin)):
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            for body in (b"{", b"\xff"):
                response = client.post(path, content=body, headers=headers)
                assert response.status_code == 400
                assert response.json()["code"] == "INVALID_JSON"

        response = client.get("/api/permisos/?estado=Otro", headers={"Authorization": f"Bearer {admin}"})
        assert response.status_code == 422


def test_staff_without_administrator_role_cannot_access_user_notifications() -> None:
    with TestClient(app) as client:
        for role in ("Seguridad", "Personal Administrativo"):
            token, _ = create_tokens({"id": 1, "tipo": "trabajador", "rol": role})
            headers = {"Authorization": f"Bearer {token}"}
            assert client.get("/api/notificaciones/usuario/1", headers=headers).status_code == 403
            assert client.get("/api/notificaciones/usuario/1/no-leidas", headers=headers).status_code == 403
            assert client.patch("/api/notificaciones/1/leido", headers=headers).status_code == 403
            assert client.patch("/api/notificaciones/usuario/1/leidas", headers=headers).status_code == 403


def test_reservation_details_keep_daily_agenda_and_limit_history_to_administrators(monkeypatch) -> None:
    admin, _ = create_tokens({"id": 1, "tipo": "trabajador", "rol": "Administrador"})
    guard, _ = create_tokens({"id": 2, "tipo": "trabajador", "rol": "Seguridad"})
    admin_headers = {"Authorization": f"Bearer {admin}"}
    guard_headers = {"Authorization": f"Bearer {guard}"}
    details = AsyncMock(return_value=[])
    monkeypatch.setattr(permisos, "accepted_details", details)
    endpoint = "/api/permisos/aceptado-detalle"
    with TestClient(app) as client:
        assert client.get(f"{endpoint}?historial=true", headers=guard_headers).status_code == 403
        details.assert_not_awaited()
        assert client.get(endpoint, headers=guard_headers).status_code == 200
        assert details.await_args.kwargs == {"include_history": False}
        assert client.get(f"{endpoint}?historial=true", headers=admin_headers).status_code == 200
        assert details.await_args.kwargs == {"include_history": True}


def test_openapi_contains_existing_route_prefixes() -> None:
    with TestClient(app) as client:
        document = client.get("/openapi.json").json()
    paths = document["paths"]
    assert "/api/auth/login/usuario" in paths
    assert "/api/permisos/" in paths
    assert "/api/disciplinas/" in paths
    assert "/api/notificaciones/" in paths
    assert "/api/permisos/revision-automatica" in paths
    assert "/api/reportes/resumen" in paths
    assert "/api/reportes/pdf" in paths
    assert "/api/reportes/estado" in paths
    assert "/api/reportes/regenerar" in paths
    assert "delete" in paths["/api/reportes"]
    assert "/api/chatbot/" in paths
    assert "post" in paths["/api/chatbot/conversacion"]
    original_paths = {
        path: operations for path, operations in paths.items()
        if not path.startswith(("/api/aprendizaje/", "/api/administracion/"))
    }
    assert sum(len(operations) for operations in original_paths.values()) == 66
    assert "get" in paths["/api/administracion/inicio"]
    assert "get" in paths["/api/aprendizaje/recomendaciones"]
    assert "post" in paths["/api/aprendizaje/asistencias/{detalle_id}"]
    assert "post" in paths["/api/aprendizaje/medidas/{medida_id}/revision"]
    status_schema = document["components"]["schemas"]["EstadoPermisoIn"]
    assert status_schema["required"] == ["estado"]
    assert "id_t" not in status_schema["properties"]
