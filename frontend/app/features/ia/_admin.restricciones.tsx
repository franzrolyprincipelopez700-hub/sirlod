import { Form, Link, useLoaderData, type ActionFunctionArgs, type LoaderFunctionArgs } from "react-router";
import { FaCheckCircle, FaShieldAlt, FaUndo } from "react-icons/fa";
import { api } from "~/services/api.server";
import { requireRole } from "~/services/auth.server";
import { Button, Input, Select } from "~/shared/components/ui";
import { Empty } from "./charts";
import { failure, reply, validMutation } from "./learning.server";
import { card, label, localDate, Operation, Reason } from "./shared";
import type { Appeal, Measure } from "./types";
import { WorkspaceError } from "./workspace";
import "./anomaly-review.css";

type Entry = { medida: Measure; usuario_id: number; codigo: string; descargo: Appeal | null };
const route = "/dashboard/restricciones";
const endpoint = "/aprendizaje";

export async function loader({ request }: LoaderFunctionArgs) {
  await requireRole(request, "trabajador", "Administrador");
  const search = new URL(request.url).searchParams;
  const query = new URLSearchParams({
    codigo: search.get("codigo")?.trim() ?? "",
    estado: search.get("estado") ?? "todas",
    offset: search.get("offset") ?? "0",
  });
  try {
    const result = await api.get(endpoint + "/restricciones?" + query, request) as {
      registros: Entry[];
      hay_mas: boolean;
    };
    return reply(request, { ok: true as const, ...result, filters: Object.fromEntries(query) });
  } catch (error) {
    return failure(request, error);
  }
}

export async function action({ request }: ActionFunctionArgs) {
  await requireRole(request, "trabajador", "Administrador");
  validMutation(request);
  const form = await request.formData();
  const id = String(form.get("id") ?? "");
  if (!/^[1-9]\d*$/.test(id) || !Number.isSafeInteger(Number(id))) {
    return reply(request, { ok: false as const, error: "Selecciona un registro válido." }, 400);
  }
  try {
    const intent = form.get("intent");
    const text = form.get("motivo");
    if (intent === "descargo") {
      const result = await api.post(endpoint + "/descargos/" + id + "/revision", request, {
        texto: text, accion: form.get("accion"),
      });
      return reply(request, { ok: true as const, result });
    }
    if (intent === "levantar") {
      const result = await api.post(endpoint + "/medidas/" + id + "/revision", request, {
        decision: "levantar", motivo: text,
      });
      return reply(request, { ok: true as const, result });
    }
    return reply(request, { ok: false as const, error: "Operación inválida." }, 400);
  } catch (error) {
    return failure(request, error);
  }
}

function EntryCard({ entry }: { entry: Entry }) {
  const { medida: measure, descargo: appeal } = entry;
  const active = measure.estado === "confirmada" && measure.tipo !== "advertencia";
  return <article className={card + " space-y-4"}>
    <header className="flex flex-wrap items-start justify-between gap-2">
      <div>
        <h2 className="text-lg font-bold">Código {entry.codigo}</h2>
        <p className="text-sm text-slate-600">{label(measure.tipo)} · {active ? "Bloqueo vigente" : label(measure.estado)}</p>
      </div>
      <Link className="rf5-reference" to={"/dashboard/anomalias?usuario=" + entry.usuario_id + "#expediente"}>
        Ver expediente #{measure.incidente_id}
      </Link>
    </header>
    <p className="break-words text-sm">{measure.motivo}</p>
    <p className="text-sm text-slate-600">
      Inicio {localDate(measure.inicio)}{measure.fin && ` · Vence ${localDate(measure.fin)}`}
    </p>
    {appeal ? <>
      <div className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-sm">
        <p className="font-semibold">Descargo pendiente · {localDate(appeal.creado)}</p>
        <p className="whitespace-pre-wrap break-words">{appeal.texto}</p>
      </div>
      <Operation intent="descargo" id={appeal.id} label="Resolver descargo"
        confirm="¿Registrar esta resolución y aplicar la acción seleccionada?">
        <fieldset className="space-y-2">
          <legend className="text-sm font-semibold">Decisión sobre la medida</legend>
          <div className="rf5-decisions">
            <label className="rf5-choice" data-color="inspect">
              <input type="radio" name="accion" value="resolver" required />
              <span><FaShieldAlt aria-hidden="true" /><strong>{active ? "Mantener bloqueo" : "Registrar respuesta"}</strong></span>
            </label>
            {active && <label className="rf5-choice" data-color="positive">
              <input type="radio" name="accion" value="levantar" required />
              <span><FaCheckCircle aria-hidden="true" /><strong>Levantar bloqueo</strong></span>
            </label>}
            {measure.estado !== "anulada" && <label className="rf5-choice" data-color="negative">
              <input type="radio" name="accion" value="anular" required />
              <span><FaUndo aria-hidden="true" /><strong>Anular por error</strong></span>
            </label>}
          </div>
        </fieldset>
        <Reason label="Motivo de la resolución" />
      </Operation>
    </> : active && <details className="rf5-disclosure">
      <summary>Levantar bloqueo</summary>
      <Operation intent="levantar" id={measure.id} label="Levantar bloqueo"
        confirm="¿Levantar esta restricción y registrar el motivo?">
        <Reason label="Motivo del levantamiento" />
      </Operation>
    </details>}
  </article>;
}

export default function Restrictions() {
  const data = useLoaderData<typeof loader>();
  if (!data.ok) return <WorkspaceError message={data.error} />;
  const offset = Number(data.filters.offset);
  const page = (next: number) => route + "?" + new URLSearchParams({ ...data.filters, offset: String(next) });
  return <div className="space-y-4">
    <header className={card}>
      <h1 className="flex items-center gap-2 text-2xl font-bold"><FaShieldAlt aria-hidden="true" /> Restricciones y descargos</h1>
      <p className="mt-1 text-sm text-slate-600">Consulta los bloqueos vigentes y revisa las justificaciones de los estudiantes.</p>
    </header>
    <Form method="get" className={card + " flex flex-wrap items-end gap-3"}>
      <Input label="Código del estudiante" name="codigo" maxLength={15} defaultValue={data.filters.codigo} />
      <Select name="estado" label="Mostrar" defaultValue={data.filters.estado} options={[
        {value: "todas", label: "Bloqueos vigentes y descargos"},
        {value: "activas", label: "Solo bloqueos vigentes"},
        {value: "descargos", label: "Solo descargos pendientes"},
      ]} />
      <Button type="submit" size="sm">Buscar</Button>
    </Form>
    {data.registros.length === 0 ? <Empty>No se encontraron bloqueos o descargos con este filtro.</Empty>
      : <div className="grid gap-4 xl:grid-cols-2">
        {data.registros.map(entry => <EntryCard key={entry.medida.id} entry={entry} />)}
      </div>}
    {(offset > 0 || data.hay_mas) && <nav className="flex gap-4 text-sm" aria-label="Páginas de restricciones">
      {offset > 0 && <Link className="underline" to={page(Math.max(0, offset - 30))}>Anterior</Link>}
      {data.hay_mas && <Link className="underline" to={page(offset + 30)}>Siguiente</Link>}
    </nav>}
  </div>;
}
