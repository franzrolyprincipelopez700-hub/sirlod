import { Form, Link, useLoaderData, type ActionFunctionArgs, type LoaderFunctionArgs } from "react-router";
import { FaSearch } from "react-icons/fa";
import { api } from "~/services/api.server";
import { requireRole } from "~/services/auth.server";
import { Button, Input } from "~/shared/components/ui";
import { dayLabel, Empty } from "./charts";
import { failure, reply, validMutation } from "./learning.server";
import { card, localDate, Operation, Reason } from "./shared";
import { WorkspaceError } from "./workspace";

interface VerificationTask {
  incidente_id: number;
  solicitud_id: number;
  permiso_id: number;
  turno_id: number;
  codigo: string;
  losa: string;
  fecha: string;
  hora_inicio: string;
  hora_fin: string;
  motivo: string;
  creado: string;
}

const route = "/seguridad/verificaciones";
const endpoint = "/aprendizaje/incidentes";
const pageSize = 50;
const positiveId = (value: string) => /^[1-9]\d*$/.test(value) && Number.isSafeInteger(Number(value));

export async function loader({ request }: LoaderFunctionArgs) {
  await requireRole(request, "trabajador", "Seguridad");
  const search = new URL(request.url).searchParams;
  const incident = search.get("incidente") ?? "";
  const offset = search.get("offset") ?? "0";
  try {
    const params = new URLSearchParams({ offset });
    if (incident) params.set("incidente", incident);
    const result = await api.get(endpoint + "/verificaciones?" + params, request) as {
      solicitudes: VerificationTask[];
      hay_mas: boolean;
    };
    return reply(request, { ok: true as const, ...result, incident, offset: Number(offset) });
  } catch (error) {
    return failure(request, error);
  }
}

export async function action({ request }: ActionFunctionArgs) {
  await requireRole(request, "trabajador", "Seguridad");
  validMutation(request);
  const form = await request.formData();
  const id = String(form.get("id") ?? "");
  const requestId = String(form.get("solicitud_id") ?? "");
  if (!positiveId(id) || !positiveId(requestId)) {
    return reply(request, { ok: false as const, error: "Selecciona una solicitud válida." }, 400);
  }
  try {
    const result = await api.post(endpoint + "/" + id + "/verificacion/respuesta", request, {
      solicitud_id: Number(requestId),
      resultado: form.get("resultado"),
      referencia: form.get("referencia"),
      evidencia: form.get("evidencia"),
    });
    return reply(request, { ok: true as const, result });
  } catch (error) {
    return failure(request, error);
  }
}

function Task({ task }: { task: VerificationTask }) {
  return <article className={card + " space-y-4"}>
    <header>
      <h2 className="text-lg font-bold">Expediente #{task.incidente_id} · Permiso #{task.permiso_id}</h2>
      <p className="text-sm text-slate-600">
        {task.losa} · {dayLabel(task.fecha)} · {task.hora_inicio.slice(0, 5)}–{task.hora_fin.slice(0, 5)}
      </p>
      <p className="text-sm text-slate-600">Titular {task.codigo} · Bloque #{task.turno_id}</p>
    </header>
    <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-sm">
      <p className="font-semibold">Solicitud de Administración · {localDate(task.creado)}</p>
      <p className="break-words">{task.motivo}</p>
    </div>
    <Operation intent="verificar" id={task.incidente_id} label="Enviar resultado"
      confirm="¿Enviar a Administración el resultado documentado de la verificación?">
      <input type="hidden" name="solicitud_id" value={task.solicitud_id} />
      <fieldset className="space-y-2">
        <legend className="text-sm font-semibold">Resultado de la verificación</legend>
        <div className="grid gap-2 sm:grid-cols-2">
          <label className="flex gap-2 rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-900">
            <input type="radio" name="resultado" value="acreditada" required /> Inasistencia acreditada
          </label>
          <label className="flex gap-2 rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
            <input type="radio" name="resultado" value="no_acreditada" required /> Inasistencia sin acreditar
          </label>
        </div>
      </fieldset>
      <Reason name="referencia" label="Acta o fuente consultada" />
      <Reason name="evidencia" label="Resultado y evidencia de la revisión" />
    </Operation>
  </article>;
}

export default function SecurityVerifications() {
  const data = useLoaderData<typeof loader>();
  if (!data.ok) return <WorkspaceError message={data.error} />;
  const page = (offset: number) => route + "?" + new URLSearchParams({
    offset: String(offset), ...(data.incident ? { incidente: data.incident } : {}),
  });
  return <div className="space-y-4">
    <header className={card}>
      <h1 className="flex items-center gap-2 text-2xl font-bold"><FaSearch aria-hidden="true" /> Verificación de faltas</h1>
      <p className="mt-1 text-sm text-slate-600">Revisa las solicitudes de Administración y documenta lo que se pudo comprobar en cada turno.</p>
    </header>
    <Form method="get" className={card + " flex flex-wrap items-end gap-3"}>
      <Input label="N.º de expediente" type="number" min={1} name="incidente" defaultValue={data.incident} />
      <Button type="submit" size="sm">Buscar</Button>
      {data.incident && <Link to={route} className="px-2 py-2 text-sm underline">Ver todas</Link>}
    </Form>
    {!data.solicitudes.length ? <Empty>No hay solicitudes de verificación pendientes para esta búsqueda.</Empty>
      : <div className="grid gap-4 xl:grid-cols-2">
        {data.solicitudes.map(task => <Task key={task.solicitud_id} task={task} />)}
      </div>}
    {(data.offset > 0 || data.hay_mas) && <nav aria-label="Páginas de solicitudes" className="flex gap-4 text-sm">
      {data.offset > 0 && <Link to={page(Math.max(0, data.offset - pageSize))} className="underline">Anterior</Link>}
      {data.hay_mas && <Link to={page(data.offset + pageSize)} className="underline">Siguiente</Link>}
    </nav>}
  </div>;
}
