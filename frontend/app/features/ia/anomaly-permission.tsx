import { useEffect, useId, useRef } from "react";
import { useFetcher } from "react-router";
import type { loader as resource } from "./anomaly-resource";

const dateLabel = new Intl.DateTimeFormat("es-PE", { dateStyle: "medium", timeZone: "UTC" });

export function PermissionBlocks({ id, onClose }: { id: number; onClose: () => void }) {
  const title = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const { data, load, state } = useFetcher<typeof resource>();
  const path = "/api/analisis-actividad?" + new URLSearchParams({ tipo: "permiso", id: String(id) });
  useEffect(() => { void load(path); }, [load, path]);
  useEffect(() => { dialog.current?.showModal(); }, []);
  const blocks = data?.ok && data.kind === "permiso" && data.id === id ? data.blocks : null;
  return <dialog ref={dialog} className="rf5-permit-dialog rf5-surface" aria-labelledby={title} onClose={onClose}>
    <div className="rf5-head"><h3 id={title}>Bloques del permiso #{id}</h3>
      <button type="button" className="rf5-quiet" onClick={() => dialog.current?.close()}>Cerrar</button></div>
    {data?.ok === false && state === "idle" ? <div className="rf5-error" role="alert">{data.error}
      <button type="button" className="rf5-quiet" onClick={() => load(path)}>Reintentar</button></div>
      : !blocks ? <p className="rf5-hint" role="status">Consultando los bloques guardados…</p>
      : !blocks.length ? <p className="rf5-empty">El permiso consultado no tiene bloques disponibles.</p>
      : <><p className="rf5-hint">Estado actual del permiso · <strong>{blocks[0].estado}</strong></p>
        <ul className="rf5-blocks">{blocks.map((block, index) => <li key={index}>
            <strong>Losa {block.id_l} · {dateLabel.format(new Date(block.fecha + "T12:00:00Z"))}</strong>
            <span>{block.hora_inicio.slice(0, 5)} – {block.hora_fin.slice(0, 5)}
              {block.disciplina && " · " + block.disciplina}</span>
            {block.ubicacion && <small>{block.ubicacion}</small>}
          </li>)}</ul></>}
  </dialog>;
}
