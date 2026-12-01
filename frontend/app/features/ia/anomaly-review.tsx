import { useEffect, useId, useState } from "react";
import { Link, useFetcher } from "react-router";
import { FaCheckCircle, FaFileAlt, FaHistory, FaSearch, FaShieldAlt, FaTimesCircle, FaUndo } from "react-icons/fa";
import { Select } from "~/shared/components/ui";
import { PermissionBlocks } from "./anomaly-permission";
import type { loader } from "./anomaly-resource";
import type { CaseContext } from "./anomaly-types";
import { label, localDate, Operation } from "./shared";
import type { Case } from "./types";

export const severities = [{ value: "ordinaria", label: "Ordinaria" }, { value: "grave", label: "Grave" }];
const scoreFormat = new Intl.NumberFormat("es-PE", { maximumFractionDigits: 4 });
const quantity = new Intl.NumberFormat("es-PE", { maximumFractionDigits: 1 });
const dayLabel = (value: string) => new Intl.DateTimeFormat("es-PE", {
  dateStyle: "medium", timeZone: "UTC",
}).format(new Date(value + "T12:00:00Z"));
const reviewEndpoint = "/api/analisis-actividad";

function ModelReason({ evidence }: { evidence: Record<string, unknown> }) {
  const { puntuacion, umbral } = evidence;
  const hasScore = typeof puntuacion === "number" && Number.isFinite(puntuacion) &&
    typeof umbral === "number" && Number.isFinite(umbral);
  const values = typeof evidence.variables === "object" && evidence.variables ? evidence.variables : evidence;
  const metrics = values as Record<string, unknown>;
  const recoveredSignals = ([
    ["solicitudes", "Solicitudes registradas", metrics.solicitudes_media_previa],
    ["intentos_rechazados", "Intentos rechazados", null],
    ["cancelaciones", "Cancelaciones fechadas", null],
    ["repeticiones_franja", "Intentos en la franja más repetida", null],
  ] as const).flatMap(([key, nombre, reference]) => {
    const value = metrics[key];
    return typeof value === "number" && Number.isFinite(value)
      ? [{ nombre, observado: value, referencia: typeof reference === "number" && Number.isFinite(reference)
          ? reference : null }] : [];
  });
  const aboveReference = recoveredSignals.filter(signal => signal.referencia != null && signal.observado > signal.referencia);
  const featured = (aboveReference.length ? aboveReference : recoveredSignals).slice(0, 3);
  return <section className="rf5-review-source" data-source="modelo">
    <div className="rf5-review-source-title"><FaSearch aria-hidden="true" /><strong>Por qué el modelo lo marcó</strong></div>
    <p>{hasScore
      ? <>La puntuación de rareza <strong>{scoreFormat.format(puntuacion)}</strong>
        {puntuacion > umbral ? " superó el umbral de revisión de " : " se comparó con el umbral de "}
        <strong>{scoreFormat.format(umbral)}</strong>.</>
      : "Este registro no conserva la puntuación o el umbral del análisis."}</p>
    {featured.length > 0 && <dl className="rf5-review-signals">{featured.map(signal => <div key={signal.nombre}>
      <dt>{signal.nombre}</dt><dd><strong>{quantity.format(signal.observado)}</strong>
        {signal.referencia != null && <span> frente a {quantity.format(signal.referencia)} de media previa</span>}
      </dd>
    </div>)}</dl>}
    <p className="rf5-hint">La señal orienta la verificación. Para confirmar una infracción se requiere un hecho documentado.</p>
  </section>;
}

export function CaseOrigin({ incident }: { incident: Case }) {
  const evidence = incident.evidencia;
  if (incident.tipo === "anomalia") return <ModelReason evidence={evidence} />;
  const absence = incident.tipo === "inasistencia";
  const recorded = typeof evidence.registro === "string" && evidence.registro.trim() ? evidence.registro : null;
  const reference = typeof evidence.referencia === "string" && evidence.referencia.trim() ? evidence.referencia : null;
  return <section className="rf5-review-source">
    <div className="rf5-review-source-title"><FaFileAlt aria-hidden="true" />
      <strong>{absence ? "Por qué se abrió este caso" : "Origen del incidente"}</strong></div>
    <p>{absence
      ? "Incidente vinculado a un registro de inasistencia. Revisa el turno y el estado de ese registro antes de decidir."
      : "El incidente se registró a partir de un hecho documentado."}</p>
    {reference && <p><strong>Referencia</strong> · {reference}</p>}
    {recorded && <blockquote>{recorded}</blockquote>}
    {!recorded && !reference && <p className="rf5-hint">El incidente no tiene una descripción de origen guardada.</p>}
  </section>;
}

function ContextDetails({ context, incident }: { context: CaseContext; incident: Case }) {
  const [permit, setPermit] = useState<number | null>(null);
  const { falta, alerta_origen: alert, antecedentes, antecedentes_validos: count } = context;
  const historyUrl = `?usuario=${incident.usuario_id}#expediente`;
  return <div className="rf5-review-context">
    {incident.asistencia_id != null && <section className="rf5-surface">
      <h4 className="rf5-review-source-title"><FaShieldAlt aria-hidden="true" /> Registro de inasistencia y turno</h4>
      {falta ? <>
        <p className="rf5-hint">Permiso #{falta.permiso_id} · Bloque #{falta.turno_id} · {falta.permiso_estado}</p>
        <p><strong>{falta.losa}</strong> · {dayLabel(falta.fecha)} · {falta.hora_inicio.slice(0, 5)}–{falta.hora_fin.slice(0, 5)}</p>
        <p className="rf5-hint">{falta.rol_registrador} · {falta.registrado_por} · {localDate(falta.registrado)}</p>
        {falta.registro !== incident.evidencia.registro && <p className="rf5-review-quote">{falta.registro}</p>}
        {falta.vigencia === "vigente" ? <p className="rf5-pill">Registro vigente del turno</p> :
          <p className="rf5-review-note">{falta.vigencia === "referencia_historica"
            ? "Este registro histórico necesita respaldo de Seguridad para poder confirmar la infracción."
            : "El registro vinculado ya no respalda una inasistencia vigente. Comprueba el permiso antes de resolver."}</p>}
        <div className="rf5-review-links">
          <button type="button" className="rf5-reference" onClick={() => setPermit(falta.permiso_id)}>Ver permiso original</button>
          {falta.tiene_documento && <a className="rf5-reference" target="_blank" rel="noreferrer"
            href={`${reviewEndpoint}?tipo=documento&id=${falta.permiso_id}`}>Ver PDF del permiso</a>}
        </div>
      </> : <p className="rf5-review-note">El registro del turno no está disponible para este incidente.</p>}
    </section>}
    {alert && <details className="rf5-disclosure">
      <summary>Consultar la alerta de origen #{alert.id}</summary>
      <ModelReason evidence={alert.evidencia} />
    </details>}
    <section className="rf5-surface">
      <h4 className="rf5-review-source-title"><FaHistory aria-hidden="true" /> Antecedentes anteriores a este caso</h4>
      {count === 0 ? <p className="rf5-hint">Esta cuenta no registra infracciones confirmadas anteriores al hecho.</p> :
        <><p><strong>{count}</strong> {count === 1 ? "infracción válida previa" : "infracciones válidas previas"}</p>
          <ul className="rf5-review-history">{antecedentes.map(item => <li key={item.id}>
            #{item.id} · {label(item.tipo)} · {localDate(item.ocurrido)}{item.gravedad && ` · ${label(item.gravedad)}`}
          </li>)}</ul></>}
      <Link className="rf5-reference" to={historyUrl}>Abrir expediente y auditoría</Link>
    </section>
    {permit != null && <PermissionBlocks id={permit} onClose={() => setPermit(null)} />}
  </div>;
}

const decisions = {
  confirmar: { title: "Confirmar infracción", color: "positive", icon: FaCheckCircle,
    detail: "El hecho está acreditado.", confirmation: "¿Confirmar esta infracción y guardar el motivo en el expediente?",
    motive: "Explica qué hecho quedó comprobado y por qué corresponde confirmarlo." },
  descartar: { title: "Descartar", color: "negative", icon: FaTimesCircle,
    detail: "La evidencia no sustenta el caso.", confirmation: "¿Descartar este caso y guardar el motivo?",
    motive: "Explica qué revisaste y por qué la evidencia no sustenta el caso." },
  solicitar_verificacion: { title: "Pedir verificación a Seguridad", color: "inspect", icon: FaSearch,
    detail: "El expediente sigue pendiente.", confirmation: "¿Enviar el expediente a Seguridad para verificar la falta?",
    motive: "Indica el acta, turno o hecho que Seguridad debe revisar." },
  anular: { title: "Anular infracción", color: "negative", icon: FaUndo,
    detail: "Corrige el antecedente y las medidas vinculadas.", confirmation: "¿Anular esta infracción y sus medidas vinculadas?",
    motive: "Explica el error detectado y el motivo de la corrección." },
} as const;

type DecisionKey = keyof typeof decisions;

function ReviewText({ name, title, hint }: { name: string; title: string; hint: string }) {
  const id = useId();
  return <div className="rf5-review-field">
    <label htmlFor={id}>{title}</label>
    <textarea id={id} name={name} rows={3} minLength={8} maxLength={2000} aria-describedby={id + "-help"} required />
    <p id={id + "-help"} className="rf5-hint">{hint}</p>
  </div>;
}

export function CaseReview({ incident }: { incident: Case }) {
  const { data, load, state } = useFetcher<typeof loader>();
  const [choice, setChoice] = useState<DecisionKey | null>(null);
  const [severity, setSeverity] = useState<"ordinaria" | "grave">("ordinaria");
  const uri = `${reviewEndpoint}?tipo=revision&id=${incident.id}`;
  useEffect(() => { void load(uri); }, [load, uri]);
  const context = data?.ok && data.kind === "revision" && data.context.incidente_id === incident.id
    ? data.context : null;
  const missingEvidence = context != null && incident.asistencia_id != null && context.falta?.vigencia !== "vigente";
  const verification = context?.verificacion;
  const requestPending = verification?.accion === "solicitar_verificacion";
  const canRequest = incident.estado === "pendiente" && missingEvidence && context?.falta?.turno_concluido && !requestPending;
  const options: DecisionKey[] = incident.estado === "confirmado" ? ["anular"]
    : incident.tipo === "anomalia"
      ? ["descartar"]
      : ["confirmar", ...(canRequest ? ["solicitar_verificacion" as const] : []), "descartar"];
  const selected = choice && options.includes(choice) ? decisions[choice] : null;
  const requesting = choice === "solicitar_verificacion";
  const effect = context?.efectos_confirmacion?.[severity];

  return <div className="rf5-review">
    {context ? <ContextDetails context={context} incident={incident} />
      : data?.ok === false && state === "idle" ? <p className="rf5-error" role="alert">{data.error}
        <button type="button" className="rf5-quiet" onClick={() => void load(uri)}>Volver a consultar</button></p>
      : <p className="rf5-hint" role="status">Consultando los registros y antecedentes…</p>}
    {verification && <section className="rf5-surface space-y-1 text-sm">
      <h4 className="font-semibold">{requestPending ? "Verificación solicitada a Seguridad"
        : verification.accion === "verificar_inasistencia" ? "Inasistencia acreditada por Seguridad"
          : "Seguridad no acreditó la inasistencia"}</h4>
      <p className="rf5-hint">{localDate(verification.creado)}</p>
      {verification.referencia && <p><strong>Fuente</strong> · {verification.referencia}</p>}
      <p className="whitespace-pre-wrap break-words">{verification.motivo}</p>
      {requestPending && incident.estado === "pendiente" && <>
        <p className="rf5-hint">La solicitud está en la bandeja Verificación de faltas. El expediente sigue pendiente.</p>
        <button type="button" className="rf5-quiet" disabled={state !== "idle"} onClick={() => void load(uri)}>
          Actualizar verificación
        </button>
      </>}
    </section>}
    <Operation intent={requesting ? "incidente-verificacion" : "incidente-revision"} id={incident.id}
      label={requesting && selected ? "Enviar solicitud" : "Registrar decisión"}
      disabled={!context || !selected || (choice === "confirmar" && missingEvidence)} confirm={selected?.confirmation}>
      <fieldset>
        <legend className="rf5-review-legend">Elige una decisión</legend>
        <div className="rf5-decisions">
          {options.map(value => {
            const option = decisions[value];
            const Icon = option.icon;
            return <label key={value} className="rf5-choice" data-color={option.color}>
              <input type="radio" name="decision" value={value} checked={choice === value}
                disabled={value === "confirmar" && missingEvidence} onChange={() => setChoice(value)} required />
              <span><Icon aria-hidden="true" /><span><strong>{option.title}</strong>
                <small>{value === "confirmar" && missingEvidence
                  ? "Disponible con evidencia vigente de Seguridad." : option.detail}</small>
              </span></span>
            </label>;
          })}
        </div>
      </fieldset>
      {selected && <div className="rf5-review-fields">
        {choice === "confirmar" && <>
          <Select name="gravedad" label="Gravedad de la infracción" options={severities} value={severity}
            onChange={event => setSeverity(event.target.value === "grave" ? "grave" : "ordinaria")} />
          {effect && <p className="rf5-review-note">
            Al confirmar se aplicará {label(effect.tipo).toLowerCase()}{effect.horas && ` de ${effect.horas} horas`}
            { ` según la regla aprobada #${effect.norma_id}.` }
          </p>}
        </>}
        <ReviewText key={choice} name="motivo" title={requesting ? "Motivo de la solicitud" : "Motivo de la decisión"} hint={selected.motive} />
        {choice === "confirmar" && incident.asistencia_id == null && <ReviewText name="evidencia" title="Referencia o detalle de la evidencia"
          hint="Indica el acta, el registro, el permiso o la fuente consultada y qué comprobaste." />}
      </div>}
    </Operation>
  </div>;
}
