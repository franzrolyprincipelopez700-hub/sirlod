import { Form } from "react-router";
import { Button, Input } from "~/shared/components/ui";

export function AbsenceDates({ filters }: { filters: Record<string, string> }) {
  return <>
    <Input type="date" name="inicio" label="Desde" defaultValue={filters.inicio} />
    <Input type="date" name="fin" label="Hasta" defaultValue={filters.fin} />
  </>;
}

export function AbsencePagination({ filters, more }: { filters: Record<string, string>; more: boolean }) {
  const offset = Number(filters.offset ?? 0);
  if (!more && !offset) return null;
  return (
    <Form method="get" aria-label="Paginación" className="flex flex-wrap items-center gap-3">
      {Object.entries(filters).filter(([name]) => name !== "offset").map(([name, value]) =>
        <input key={name} type="hidden" name={name} value={value} />)}
      {offset > 0 && <Button type="submit" name="offset" size="sm" value={Math.max(0, offset - 100)}>Anterior</Button>}
      <span className="text-sm text-slate-600">Página {1 + Math.floor(offset / 100)}</span>
      {more && <Button type="submit" name="offset" size="sm" value={offset + 100}>Siguiente</Button>}
    </Form>
  );
}
