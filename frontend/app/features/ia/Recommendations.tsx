import { useState } from "react";
import { Link, useFetcher } from "react-router";
import { Button, Select } from "~/shared/components/ui";
import { label, percent } from "./shared";
import type { Demand } from "./types";

export function Recommendations({ date, kind, disciplines, select }: {
  date: string;
  kind: "Normal" | "Especial";
  disciplines: { id_d: number; nombre: string }[];
  select: (court: number, time: string) => void;
}) {
  const fetcher = useFetcher<{ ok: true; result: Demand } | { ok: false; error: string; code?: string }>();
  const [discipline, setDiscipline] = useState("");
  const [requested, setRequested] = useState("");
  const params = new URLSearchParams({ fecha: date, tipo: kind });
  if (discipline) params.set("disciplina", discipline);
  const query = params.toString();
  const data = requested === query && fetcher.state === "idle" ? fetcher.data : undefined;
  return <section className="bg-white rounded-2xl p-5 border border-slate-200/80 shadow-xs space-y-3">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h2 className="text-sm font-bold text-slate-800">Horarios recomendados</h2>
      <div className="flex flex-wrap items-end gap-2">
        <Select className="!mb-0 min-w-40" label="Disciplina" value={discipline}
          onChange={(event) => setDiscipline(event.target.value)}
          options={[{ value: "", label: "Todas" }, ...disciplines.map((item) => ({
            value: String(item.id_d), label: item.nombre,
          }))]} />
        <Button type="button" size="sm" variant="secondary" loading={fetcher.state !== "idle"}
          onClick={() => {
            setRequested(query);
            void fetcher.load(`/api/horarios-recomendados?${query}`);
          }}>
          Buscar turnos libres
        </Button>
      </div>
    </div>
    {data?.ok === false && <p role="alert" className="text-sm text-red-700">
      {data.error} {data.code === "RESERVATION_RESTRICTED" &&
        <Link className="underline" to="/mi-situacion">Ver mi situación</Link>}
    </p>}
    {data?.ok && <div className="space-y-2">
      <p role="status" className="text-sm text-slate-600">{data.result.mensaje}</p>
      <div className="flex flex-wrap gap-2">
        {data.result.turnos.map((slot) => {
          const time = `${slot.hora_inicio.slice(0, 5)} - ${slot.hora_fin.slice(0, 5)}`;
          return <Button key={`${slot.id_l}:${time}`} type="button" size="sm" variant="secondary"
            onClick={() => select(slot.id_l, time)}>
            {slot.losa} · {time}{slot.demanda !== null && ` · ${label(slot.fuente)} ${percent(slot.demanda)}`}
          </Button>;
        })}
      </div>
    </div>}
  </section>;
}

