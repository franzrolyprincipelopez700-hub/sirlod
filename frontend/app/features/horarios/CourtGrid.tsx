import type { ReactNode } from "react";

type Court = { id_l: number; nombre: string; numero_l: string; disciplina?: string };

export const gridCell = "flex min-h-13 w-full flex-col items-center justify-center gap-0.5 rounded-md border p-1 text-center text-xs leading-tight sm:text-[0.8125rem]";

export const gridTones = {
  green: "border-emerald-600 bg-emerald-100 font-semibold text-emerald-900",
  red: "border-rose-600 bg-rose-100 font-semibold text-rose-900",
  amber: "border-2 border-dashed border-amber-600 bg-amber-100 font-semibold text-amber-900",
  neutral: "border-dotted border-slate-400 bg-slate-50 font-medium text-slate-600",
  selected: "border-emerald-700 bg-emerald-600 font-bold text-white shadow-[inset_0_0_0_2px_rgb(255_255_255/0.9)]",
};

export function CourtGrid({ label, courts, intervals, cell }: {
  label: string;
  courts: Court[];
  intervals: string[];
  cell: (court: Court, interval: string) => ReactNode;
}) {
  const ordered = [...courts].sort((a, b) =>
    a.numero_l.localeCompare(b.numero_l, "es", { numeric: true }) || a.id_l - b.id_l,
  );

  return (
    <div className="relative overflow-x-auto overscroll-x-contain rounded-xl border border-slate-200 bg-white shadow-sm" role="region" aria-label={label} tabIndex={0}>
      <table aria-label={label} className="w-full min-w-max border-separate border-spacing-1 p-1 text-left">
        <thead>
          <tr>
            <th scope="col" className="sticky left-0 z-10 w-16 bg-white px-2 pb-2 text-left align-bottom text-[11px] font-bold uppercase tracking-widest text-slate-600 sm:w-20">
              Hora
            </th>
            {ordered.map((court) => (
              <th key={court.id_l} scope="col" className="min-w-[88px] px-1 pt-1 pb-2 text-center align-bottom" title={court.disciplina}>
                <span className="block text-[11px] font-bold uppercase tracking-widest text-slate-600">Losa</span>
                <span className="mt-1 inline-grid size-11 place-items-center rounded-md bg-[#1757b8] font-display text-[26px] leading-none font-bold text-white shadow-[inset_0_0_0_3px_#1757b8,inset_0_0_0_5px_rgb(255_255_255/0.75)]">
                  {court.numero_l || court.id_l}
                </span>
                <span className="mx-auto mt-1 block max-w-32 text-xs font-semibold text-slate-700">{court.nombre}</span>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {intervals.map((interval) => {
            const [start, end] = interval.split(" - ");
            return (
              <tr key={interval}>
                <th scope="row" className="sticky left-0 z-10 w-16 bg-white px-2 text-left font-display leading-none tabular-nums sm:w-20">
                  <span className="block text-lg font-semibold text-slate-900">{start}</span>
                  <span className="block text-sm font-medium text-slate-600"><span className="sr-only"> a </span>{end}</span>
                </th>
                {ordered.map((court) => <td key={court.id_l} className="p-0">{cell(court, interval)}</td>)}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
