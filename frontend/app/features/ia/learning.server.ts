import { data } from "react-router";
import { api, ApiError, responseHeadersWithCookies } from "~/services/api.server";
import type { DashboardSummary, Demo, ModelGroup, Module, WorkspaceView } from "./types";

export async function activateVersion(request: Request, id: string) {
  if (!/^[\da-f-]{36}$/i.test(id)) throw new Response("Versión inválida", { status: 400 });
  return api.post(`/aprendizaje/modelos/${id}/activar`, request);
}

export function workspaceView(query: URLSearchParams): WorkspaceView {
  const view = query.get("vista");
  return view === "evaluacion" || view === "practica" ? "practica" : "operacion";
}

async function loadEvaluation(request: Request, module: Module) {
  try {
    return { practice: await api.get(`/aprendizaje/demo/${module}`, request) as Demo, practiceError: null };
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 409) throw error;
    const body = error.data as { message?: string; errors?: { msg?: string }[] } | undefined;
    return {
      practice: null,
      practiceError: body?.message ?? body?.errors?.[0]?.msg ?? "La versión de evaluación requiere entrenamiento.",
    };
  }
}

export async function loadWorkspace(request: Request, module: Module) {
  const query = new URL(request.url).searchParams;
  const view = workspaceView(query);
  const date = query.get("fecha");
  const filters = date ? "?" + new URLSearchParams({ fecha: date }) : "";
  const [{ modelos }, dashboard, evaluation] = await Promise.all([
    api.get("/aprendizaje/modelos", request) as Promise<{ modelos: ModelGroup[] }>,
    view === "operacion"
      ? api.get("/aprendizaje/panel/" + module + filters, request) as Promise<DashboardSummary>
      : null,
    view === "practica" ? loadEvaluation(request, module) : { practice: null, practiceError: null },
  ]);
  const model = modelos.find((item) => item.modulo === module);
  if (!model) throw new Error("El módulo solicitado no está disponible");
  return { model, view, ...evaluation, dashboard };
}

export function reply<T>(request: Request, payload: T, status = 200) {
  const headers = responseHeadersWithCookies(request);
  headers.set("Cache-Control", "no-store");
  return data(payload, { status, headers });
}

export function failure(request: Request, error: unknown) {
  if (error instanceof Response) throw error;
  if (error instanceof ApiError) {
    const body = error.data as { code?: string; errors?: { msg?: string }[] } | undefined;
    return reply(request, {
      ok: false as const,
      error: body?.errors?.[0]?.msg ?? error.message,
      code: body?.code,
    }, error.status);
  }
  return reply(request, { ok: false as const, error: "No se pudo completar la operación." }, 500);
}

export function validMutation(request: Request) {
  const site = request.headers.get("Sec-Fetch-Site");
  if (site === "cross-site") throw new Response("Solicitud de otro sitio", { status: 403 });
}

