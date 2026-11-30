import { Form, useLoaderData, type LoaderFunctionArgs } from "react-router";
import { api } from "~/services/api.server";
import { requireRole } from "~/services/auth.server";
import { Badge, Button, Input, Select } from "~/shared/components/ui";
import { AbsenceDates, AbsencePagination } from "./absence-filters";
import { dayLabel, Empty, HorizontalBars, integer, Panel } from "./charts";
import { failure, loadWorkspace, reply, workspaceView } from "./learning.server";
import { AttendancePractice } from "./practice";
import { card, localDate } from "./shared";
import type { AbsenceReport } from "./types";
import { ModelDetails, Stat, Workspace, WorkspaceError } from "./workspace";

export async function loader({ request }: LoaderFunctionArgs) {
  await requireRole(request, "trabajador", "Administrador");
  const search = new URL(request.url).searchParams;
  try {
    if (workspaceView(search) === "practica") {
      const evaluation = await loadWorkspace(request, "inasistencia");
      return reply(request, { ok: true as const, view: "practica" as const, evaluation });
    }
    const query = new URLSearchParams([...search].filter(([name, value]) => name !== "vista" && value !== ""));
    const report = await api.get("/aprendizaje/inasistencias?" + query, request) as AbsenceReport;
    return reply(request, { ok: true as const, view: "operacion" as const, report, filters: Object.fromEntries(query) });
  } catch (error) {
    return failure(request, error);
  }
}

export default function Attendance() {
  const data = useLoaderData<typeof loader>();
  if (!data.ok) return <WorkspaceError message={data.error} />;

  return <Workspace module="inasistencia" view={data.view}>
    {data.view === "practica" ? <>
      {data.evaluation.model.activo && data.evaluation.model.compatible
        ? <p className="text-sm text-slate-600">El modelo operativo tiene una versión validada.</p>
        : <p className="text-sm text-slate-600">El modelo operativo requiere datos verificados suficientes y una evaluación aprobada.</p>}
      {data.evaluation.practice
        ? <AttendancePractice data={data.evaluation.practice} />
        : <WorkspaceError message={data.evaluation.practiceError ?? "La evaluación no está disponible."} />}
      <ModelDetails model={data.evaluation.model} view="practica" />
    </> : <Report report={data.report} filters={data.filters} />}
  </Workspace>;
}

function Report({ report, filters }: { report: AbsenceReport; filters: Record<string, string> }) {
  const { resumen } = report;
  return <div className="space-y-4">
    <Form method="get" className={card + " flex flex-wrap items-end gap-3"}>
      <AbsenceDates filters={filters} />
      <Input label="Alumno o código" name="alumno" maxLength={150} defaultValue={filters.alumno} />
      <Select label="Escuela" name="escuela" defaultValue={filters.escuela ?? ""} options={[
        { value: "", label: "Todas" },
        ...report.escuelas.map((name) => ({ value: name, label: name })),
      ]} />
      <Select label="Losa" name="losa" defaultValue={filters.losa ?? ""} options={[
        { value: "", label: "Todas" },
        ...report.losas.map((court) => ({ value: String(court.id), label: court.nombre })),
      ]} />
      <Select label="Estado" name="estado" defaultValue={filters.estado ?? "vigente"} options={[
        { value: "vigente", label: "Vigentes" },
        { value: "anulada", label: "Anuladas" },
        { value: "todas", label: "Todas" },
      ]} />
      <Button type="submit" size="sm">Filtrar faltas</Button>
    </Form>
    {!report.padron_disponible && <p role="status" className="rounded-xl bg-amber-50 px-4 py-3 text-sm text-amber-900">
      El padrón UNHEVAL está temporalmente indisponible. Los registros se pueden identificar por código.
    </p>}

    <dl className="grid gap-3 sm:grid-cols-3">
      <Stat label="Faltas vigentes" value={integer.format(resumen.vigentes)} detail="Inasistencias documentadas" />
      <Stat label="Titulares con faltas" value={integer.format(resumen.por_alumno.length)} detail="En el periodo y filtros seleccionados" />
      <Stat label="Faltas anuladas" value={integer.format(resumen.anuladas)} detail="Correcciones conservadas en auditoría" />
    </dl>
    {resumen.vigentes > 0 && <div className="grid gap-4 lg:grid-cols-2">
      <Panel title="Faltas por escuela" subtitle="Inasistencias vigentes">
        <HorizontalBars data={resumen.por_escuela.slice(0, 8).map((row) => ({ label: row.escuela, value: row.total }))} label="Faltas por escuela" />
      </Panel>
      <Panel title="Titulares de permisos" subtitle="Hasta ocho titulares con más faltas vigentes">
        <ol className="divide-y divide-slate-200 text-sm">
          {resumen.por_alumno.slice(0, 8).map((row) => <li key={row.codigo} className="flex items-start justify-between gap-3 py-2">
            <span><strong className="block">{row.nombre}</strong><span className="text-xs text-slate-600">{row.codigo} · {row.escuela}</span></span>
            <Badge variant="warning">{integer.format(row.total)} {row.total === 1 ? "falta" : "faltas"}</Badge>
          </li>)}
        </ol>
      </Panel>
    </div>}
    <h2 className="text-xl font-bold">Faltas documentadas</h2>
    {report.faltas.length === 0
      ? <Empty>No hay inasistencias con los filtros seleccionados.</Empty>
      : <div className="grid gap-4 xl:grid-cols-2">
        {report.faltas.map((row) => <article key={row.falta_id} className={card + " space-y-3"}>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h3 className="text-lg font-bold">{row.nombre || "Titular " + row.codigo}</h3>
              <p className="text-sm text-slate-600">{row.codigo} · {row.escuela || "Sin escuela registrada"}</p>
            </div>
            <Badge variant={row.estado === "vigente" ? "warning" : "neutral"} dot>
              {row.estado === "vigente" ? "Vigente" : "Anulada"}
            </Badge>
          </div>
          <p className="text-sm text-slate-700">{dayLabel(row.fecha)} · {row.hora_inicio.slice(0, 5)}–{row.hora_fin.slice(0, 5)} · {row.losa} · Permiso #{row.permiso_id}</p>
          <details className="rounded-lg bg-slate-50 p-3 text-sm">
            <summary className="cursor-pointer font-semibold">Ver evidencia y registro</summary>
            <p className="mt-2 whitespace-pre-wrap break-words">{row.evidencia}</p>
            <p className="mt-1 text-xs text-slate-600">{row.registrado_por} · {localDate(row.registrado)}</p>
            {row.correccion && <div className="mt-2 border-t border-slate-200 pt-2">
              <strong>Motivo de anulación</strong>
              <p className="break-words">{row.correccion.motivo}</p>
              <p className="text-xs text-slate-600">Personal #{row.correccion.actor_id} · {localDate(row.correccion.fecha)}</p>
            </div>}
          </details>
        </article>)}
      </div>}
    <AbsencePagination filters={filters} more={report.hay_mas} />
  </div>;
}
