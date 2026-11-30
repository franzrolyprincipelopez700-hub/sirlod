import { Form, Link, useLoaderData, useNavigation } from "react-router";
import type { LoaderFunctionArgs } from "react-router";
import { FaArrowDown, FaArrowUp, FaCalendarAlt, FaChartLine, FaCheck, FaMinus, FaTimes } from "react-icons/fa";
import { CourtGrid, gridCell, gridTones } from "~/features/horarios/CourtGrid";
import { reply } from "~/features/ia/learning.server";
import { campusDate, percent } from "~/features/ia/shared";
import type { Demand, DemandSlot } from "~/features/ia/types";
import { api, ApiError } from "~/services/api.server";
import { requireRole } from "~/services/auth.server";
import { ROLES } from "~/shared/types/roles";

export async function loader({ request }: LoaderFunctionArgs) {
  await requireRole(request, ROLES.USUARIO.tipo);
  const hoy = campusDate.format(new Date());
  const limite = new Date(hoy + "T12:00:00Z");
  limite.setUTCDate(limite.getUTCDate() + 30);
  const hasta = campusDate.format(limite);
  const fecha = new URL(request.url).searchParams.get("fecha") || hoy;
  const dates = { hoy, hasta, fecha };

  if (!/^\d{4}-\d{2}-\d{2}$/.test(fecha) || fecha < hoy || fecha > hasta) {
    return reply(request, { ...dates, fecha: hoy, result: null, error: "Elige una fecha dentro de los próximos 30 días." }, 422);
  }

  try {
    const result = await api.get("/aprendizaje/ocupacion?" + new URLSearchParams({ fecha }), request) as Demand;
    return reply(request, { ...dates, result, error: null });
  } catch (error) {
    if (error instanceof Response) throw error;
    const invalid = error instanceof ApiError && error.status === 422;
    return reply(request, {
      ...dates,
      result: null,
      error: invalid ? "Elige una fecha válida dentro de los próximos 30 días." : "No pudimos cargar la ocupación. Vuelve a consultar en unos instantes.",
    }, invalid ? 422 : 503);
  }
}

const intervalFor = (slot: DemandSlot) => slot.hora_inicio.slice(0, 5) + " - " + slot.hora_fin.slice(0, 5);

function DemandCell({ slot }: { slot?: DemandSlot }) {
  if (!slot) return <span className={gridCell + " " + gridTones.neutral}>Sin datos</span>;
  if (!slot.disponible) {
    return <span className={gridCell + " " + gridTones.red}><FaTimes aria-hidden="true" />No disponible</span>;
  }
  if (slot.demanda === null) {
    return (
      <span className={gridCell + " " + gridTones.neutral}>
        <FaCheck className="text-emerald-700" aria-hidden="true" />Libre<span>Sin estimación</span>
      </span>
    );
  }

  const level = slot.demanda >= 0.7
    ? { label: "Alta", tone: gridTones.red, Icon: FaArrowUp }
    : slot.demanda >= 0.45
      ? { label: "Media", tone: gridTones.amber, Icon: FaMinus }
      : { label: "Baja", tone: gridTones.green, Icon: FaArrowDown };
  const source = slot.fuente === "modelo_real" ? "Ocupación estimada" : "Frecuencia histórica";
  return (
    <span className={gridCell + " " + level.tone} title={source}>
      <level.Icon aria-hidden="true" />
      <strong className="text-sm tabular-nums">{percent(slot.demanda)}</strong>
      <span>{level.label} · {slot.fuente === "modelo_real" ? "Modelo" : "Historial"}</span>
    </span>
  );
}

export default function PrediccionesUsuario() {
  const { hoy, hasta, fecha, result, error } = useLoaderData<typeof loader>();
  const navigation = useNavigation();
  const loading = navigation.location?.pathname === "/predicciones";
  const slots = result?.turnos ?? [];
  const courtMap = new Map(slots.map((slot) => [
    slot.id_l, { id_l: slot.id_l, nombre: slot.losa, numero_l: slot.numero_l },
  ]));
  const intervals = [...new Set(slots.map(intervalFor))].sort();
  const byCell = new Map(slots.map((slot) => [slot.id_l + ":" + intervalFor(slot), slot]));
  const free = slots.filter((slot) => slot.disponible);
  const modeled = free.filter((slot) => slot.fuente === "modelo_real" && slot.demanda !== null);
  const scored = modeled.length > 0 ? modeled : free.filter((slot) => slot.demanda !== null);
  const average = scored.length ? scored.reduce((sum, slot) => sum + (slot.demanda ?? 0), 0) / scored.length : null;
  const best = [...scored].sort((a, b) =>
    (a.demanda ?? 0) - (b.demanda ?? 0) || a.hora_inicio.localeCompare(b.hora_inicio),
  )[0];

  const metrics = [
    { label: modeled.length ? "Ocupación estimada media" : "Frecuencia histórica media", value: average === null ? "Sin estimación" : percent(average), detail: scored.length > 0 ? `${scored.length} bloques libres con datos` : null },
    { label: "Bloque de menor demanda", value: best ? best.hora_inicio.slice(0, 5) : "Por determinar", detail: best?.losa },
    { label: "Bloques libres", value: free.length, detail: `${slots.length} bloques consultados` },
  ];

  return (
    <div className="mx-auto w-full max-w-6xl space-y-4 pb-10">
      <header className="flex flex-wrap items-end justify-between gap-4 rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
        <div>
          <h1 className="flex items-center gap-2 text-3xl font-bold text-slate-900">
            <FaChartLine size={19} className="text-[#1B6EB6]" aria-hidden="true" />
            Predicción de ocupación
          </h1>
          <p className="mt-1 text-sm text-slate-600">Consulta la demanda y los bloques libres por fecha y losa. Hora de Lima.</p>
        </div>
        <Form method="get" className="flex flex-wrap items-end gap-2">
          <label className="grid gap-1 text-xs font-semibold text-slate-700">
            Fecha
            <span className="flex min-h-10 items-center gap-2 rounded-lg border border-slate-300 bg-slate-50 px-3">
              <FaCalendarAlt className="text-slate-500" aria-hidden="true" />
              <input key={fecha} type="date" name="fecha" defaultValue={fecha} min={hoy} max={hasta} required className="text-sm text-slate-900" />
            </span>
          </label>
          <button type="submit" disabled={loading} className="min-h-10 cursor-pointer rounded-lg bg-[#1B6EB6] px-4 text-sm font-semibold text-white hover:bg-[#155994] disabled:opacity-60">
            {loading ? "Consultando…" : "Consultar"}
          </button>
        </Form>
      </header>

      <div aria-busy={loading}>
        {error || !slots.length ? (
          <p role={error ? "alert" : "status"} className="rounded-xl border border-dashed border-slate-300 bg-white p-7 text-center text-sm text-slate-600">
            {error ?? result?.mensaje}
          </p>
        ) : (
          <div className="space-y-4">
            <dl className="grid gap-3 sm:grid-cols-3">
              {metrics.map(({ label, value, detail }) => (
                <div key={label} className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
                  <dt className="text-xs font-bold tracking-wide text-slate-600 uppercase">{label}</dt>
                  <dd className="mt-1 font-display text-3xl font-bold leading-tight text-slate-900">{value}</dd>
                  {detail && <dd className="mt-1 text-xs text-slate-600">{detail}</dd>}
                </div>
              ))}
            </dl>

            <CourtGrid label="Ocupación estimada por hora y losa" courts={[...courtMap.values()]} intervals={intervals}
              cell={(court, interval) => <DemandCell slot={byCell.get(court.id_l + ":" + interval)} />} />

            <div className="flex flex-wrap items-center justify-between gap-3">
              <ul aria-label="Niveles de demanda" className="flex flex-wrap gap-2 text-xs">
                <li className="rounded-full bg-emerald-100 px-3 py-1 font-semibold text-emerald-900">Baja &lt; 45 %</li>
                <li className="rounded-full bg-amber-100 px-3 py-1 font-semibold text-amber-900">Media 45 % a &lt; 70 %</li>
                <li className="rounded-full bg-rose-100 px-3 py-1 font-semibold text-rose-900">Alta ≥ 70 %</li>
              </ul>
              {free.length > 0 && (
                <Link to={"/horario?" + new URLSearchParams({ fecha })} className="inline-flex min-h-10 items-center rounded-lg bg-[#1B6EB6] px-4 text-sm font-semibold text-white hover:bg-[#155994]">
                  Ver horarios para reservar
                </Link>
              )}
            </div>
            <p className="text-xs text-slate-600">Los bloques marcados como libres se pueden consultar en Horarios de atención para comprobar si tu cuenta puede reservarlos.</p>
          </div>
        )}
      </div>
    </div>
  );
}
