import { redirect, type LoaderFunctionArgs } from "react-router";
import { api } from "~/services/api.server";
import { requireRole } from "~/services/auth.server";
import type { CaseContext, PermissionBlock } from "./anomaly-types";
import { failure, reply } from "./learning.server";

export async function loader({ request }: LoaderFunctionArgs) {
  await requireRole(request, "trabajador", "Administrador");
  const query = new URL(request.url).searchParams;
  try {
    const kind = query.get("tipo");
    if (kind === "permiso" || kind === "revision" || kind === "documento") {
      const id = query.get("id") ?? "";
      if (!/^[1-9]\d*$/.test(id) || !Number.isSafeInteger(Number(id))) {
        return reply(request, { ok: false as const, error: "La referencia del registro es inválida." }, 400);
      }
      if (kind === "revision") {
        const context = await api.get(`/aprendizaje/incidentes/${id}/contexto`, request) as CaseContext;
        return reply(request, { ok: true as const, kind: "revision" as const, context });
      }
      if (kind === "documento") {
        const doc = await api.get(`/permisos/${id}/documento`, request) as { url_drive?: string };
        if (doc.url_drive && /^https?:\/\//i.test(doc.url_drive)) {
          return redirect(doc.url_drive, { headers: { "Cache-Control": "no-store", "Referrer-Policy": "no-referrer" } });
        }
        return reply(request, { ok: false as const, error: "El permiso no tiene un documento disponible." }, 404);
      }
      const { data: blocks } = await api.get("/permisos/detalles/" + id, request) as { data: PermissionBlock[] };
      return reply(request, { ok: true as const, kind: "permiso" as const, id: Number(id), blocks });
    }
    return reply(request, { ok: false as const, error: "Selecciona un registro válido." }, 400);
  } catch (error) {
    return failure(request, error);
  }
}
