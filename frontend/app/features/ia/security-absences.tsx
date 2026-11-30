import { Form, useLoaderData, type ActionFunctionArgs, type LoaderFunctionArgs } from "react-router";
import { FaClipboardCheck } from "react-icons/fa";
import { api } from "~/services/api.server";
import { requireRole } from "~/services/auth.server";
import { Badge, Button, Input } from "~/shared/components/ui";
import { AbsenceDates, AbsencePagination } from "./absence-filters";
import { dayLabel, Empty } from "./charts";
import { failure, reply, validMutation } from "./learning.server";
import { card, Operation, Reason } from "./shared";
import type { SecurityTurn } from "./types";
import { WorkspaceError } from "./workspace";

export async function loader({ request }: LoaderFunctionArgs) {
  await requireRole(request, "trabajador", "Seguridad");
  const query = new URLSearchParams([...new URL(request.url).searchParams].filter(([, value]) => value !== ""));
  try {
    const result = await api.get("/aprendizaje/asistencias?" + query, request) as {
      turnos: SecurityTurn[]; hay_mas: boolean;
    };
    return reply(request, { ok: true as const, filters: Object.fromEntries(query), ...result });
  } catch (error) {
    return failure(request, error);
  }
}

export async function action({ request }: ActionFunctionArgs) {
  await requireRole(request, "trabajador", "Seguridad");
  validMutation(request);
  const form = await request.formData();
  const detail = Number(form.get("id"));
  const intent = form.get("intent");
  if (!Number.isSafeInteger(detail) || detail <= 0) {
    throw new Response("Selecciona un turno válido", { status: 400 });
  }
  const base = "/aprendizaje/asistencias/" + detail;
  try {
    if (intent === "ausencia") {
      const result = await api.post(base, request, { evidencia: form.get("evidencia") });
      return reply(request, { ok: true as const, result });
    }
    if (intent === "anular") {
      const absence = Number(form.get("falta_id"));
      if (!Number.isSafeInteger(absence) || absence <= 0) {
        throw new Response("Selecciona una inasistencia válida", { status: 400 });
      }
      const result = await api.post(base + "/anular/" + absence, request, { motivo: form.get("motivo") });
      return reply(request, { ok: true as const, result });
    }
    if (intent === "incidente") {
      const result = await api.post(base + "/incidentes", request, {
        falta_id: form.get("falta_id") ? Number(form.get("falta_id")) : null,
        referencia_hecho: form.get("referencia_hecho"),
        evidencia: form.get("evidencia"),
      });
      return reply(request, { ok: true as const, result });
    }
    throw new Response("Operación inválida", { status: 400 });
  } catch (error) {
    return failure(request, error);
  }
}

export default function SecurityAbsences() {
  const data = useLoaderData<typeof loader>();
  if (!data.ok) return <WorkspaceError message={data.error} />;

  return <div className="space-y-4">
    <header className={card}>
      <h1 className="flex items-center gap-2 text-2xl font-bold"><FaClipboardCheck aria-hidden="true" /> Registro de faltas</h1>
      <p className="mt-1 text-sm text-slate-600">Busca el permiso del titular y documenta la falta comprobada de un turno concluido.</p>
    </header>
    <Form method="get" className={card + " flex flex-wrap items-end gap-3"}>
      <AbsenceDates filters={data.filters} />
      <Input label="N.º de permiso" type="number" min={1} name="permiso" defaultValue={data.filters.permiso} />
      <Input label="Código del titular" name="codigo" maxLength={15} defaultValue={data.filters.codigo} />
      <Button type="submit" size="sm">Buscar turnos</Button>
    </Form>
    {data.turnos.length === 0 ? <Empty>No hay turnos aceptados y concluidos para este filtro.</Empty>
      : <div className="grid gap-4 xl:grid-cols-2">
        {data.turnos.map((turn) => <article key={turn.detalle_id} className={card + " space-y-3"}>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 className="text-lg font-bold">{turn.losa} · Permiso #{turn.permiso_id}</h2>
              <p className="text-sm text-slate-600">
                {dayLabel(turn.fecha)} · {turn.hora_inicio.slice(0, 5)}–{turn.hora_fin.slice(0, 5)} · Titular {turn.codigo}
              </p>
            </div>
            {turn.falta_id && <Badge variant="warning" dot>Inasistencia registrada</Badge>}
          </div>
          {turn.falta_id ? <details key="annul" className="space-y-2">
            <summary className="cursor-pointer text-sm font-semibold">Ver evidencia o anular falta</summary>
            <p className="break-words text-sm text-slate-600">{turn.evidencia}</p>
            <Operation intent="anular" id={turn.detalle_id} label="Anular inasistencia"
              confirm="¿Anular esta inasistencia y conservar el motivo en el historial?">
              <input type="hidden" name="falta_id" value={turn.falta_id} />
              <Reason label="Motivo de anulación" />
            </Operation>
          </details> : <details key="record" className="space-y-2">
            <summary className="cursor-pointer text-sm font-semibold">Documentar una inasistencia</summary>
            <Operation intent="ausencia" id={turn.detalle_id} label="Registrar inasistencia"
              confirm="¿Confirmas que la evidencia corresponde a la inasistencia de este titular?">
              <Reason name="evidencia" label="Evidencia de la inasistencia" />
            </Operation>
          </details>}
          {turn.falta_id && <details className="space-y-2 border-t border-slate-200 pt-2">
            <summary className="cursor-pointer text-sm font-semibold">Enviar esta falta a revisión</summary>
            <Operation intent="incidente" id={turn.detalle_id} label="Enviar a revisión"
              confirm="¿Enviar esta inasistencia como incidente a Alertas de actividad?">
              <input type="hidden" name="falta_id" value={turn.falta_id} />
              <Reason name="referencia_hecho" label="Referencia del acta o registro" />
              <Reason name="evidencia" label="Evidencia para la revisión" />
            </Operation>
          </details>}
          <details className="space-y-2 border-t border-slate-200 pt-2">
            <summary className="cursor-pointer text-sm font-semibold">Documentar otra infracción</summary>
            <Operation intent="incidente" id={turn.detalle_id} label="Registrar incidente"
              confirm="¿Enviar este incidente documentado para revisión en Alertas de actividad?">
              <Reason name="referencia_hecho" label="Referencia del acta o registro" />
              <Reason name="evidencia" label="Descripción y evidencia del hecho" />
            </Operation>
          </details>
        </article>)}
      </div>}
    <AbsencePagination filters={data.filters} more={data.hay_mas} />
  </div>;
}
