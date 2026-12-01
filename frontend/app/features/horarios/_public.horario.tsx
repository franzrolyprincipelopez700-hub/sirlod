import { useNavigate } from "react-router";
import { showReservationRestriction } from "~/features/ia/restriction-notice";
import { useState } from "react";
import { Link, useLoaderData, useRevalidator, data, redirect, isRouteErrorResponse, useRouteError } from "react-router";
import type { LoaderFunctionArgs, ActionFunctionArgs } from "react-router";
import Swal from "sweetalert2";
import { requireAuth } from "~/services/auth.server";
import { api, responseHeadersWithCookies } from "~/services/api.server";
import { ROLES } from "~/shared/types/roles";
import { uploadLimitMb } from "~/lib/constants";
import {
  normalizeReservationApiError,
  reservationErrorMessage,
  reservationErrorTitle,
  type ReservationErrorPayload,
} from "~/lib/reservation-errors";
import { Button, Modal } from "~/shared/components/ui";
import { Recommendations } from "~/features/ia/Recommendations";
import { campusDate } from "~/features/ia/shared";
import { CourtGrid, gridCell, gridTones } from "./CourtGrid";
import {
  FaCheck,
  FaTimes,
  FaCalendarAlt,
  FaClock,
  FaChartLine,
  FaFileUpload,
  FaCalendarCheck,
  FaInfoCircle,
  FaShieldAlt,
  FaFutbol,
  FaLayerGroup,
} from "react-icons/fa";

interface Ocupado {
  id_l: number;
  fecha: string;
  hora_inicio: string;
  hora_fin: string;
  tipo: "Normal" | "Especial";
  estado: "Pendiente" | "Aceptado";
}

interface Losa {
  id_l: number;
  nombre: string;
  numero_l: string;
  id_d: number;
  estado?: string;
}

interface Disciplina {
  id_d: number;
  nombre: string;
  estado?: string;
}

interface Config {
  hora_min_apertura: string;
  hora_max_apertura: string;
}

interface Seleccion {
  losaId: number;
  horario: string;
}

const MAX_PDF_MB = uploadLimitMb(10);
const MAX_PDF_SIZE = MAX_PDF_MB * 1024 * 1024;

const esPdfValido = (archivo: File) =>
  archivo.type === "application/pdf" &&
  archivo.name.toLowerCase().endsWith(".pdf") &&
  archivo.size > 0 &&
  archivo.size <= MAX_PDF_SIZE;

const fechaCivil = (valor: string) => valor.slice(0, 10);

function segundosDelDia(valor: unknown): number | null {
  if (typeof valor !== "string" || !/^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?$/.test(valor)) return null;
  const [horas, minutos, segundos = 0] = valor.split(":").map(Number);
  return horas * 3600 + minutos * 60 + segundos;
}

function disponibilidadNoConfirmada(request: Request) {
  return data("No se pudo confirmar la disponibilidad de las losas. Intenta de nuevo.", {
    status: 503,
    headers: responseHeadersWithCookies(request),
  });
}

export async function loader({ request }: LoaderFunctionArgs) {
  const user = await requireAuth(request);

  if (user.tipo !== ROLES.USUARIO.tipo) {
    if (user.tipo === ROLES.ADMIN.tipo && user.rol === ROLES.ADMIN.rol) {
      throw redirect("/dashboard/inicio");
    }
    if (user.tipo === ROLES.SEGURIDAD.tipo && user.rol === ROLES.SEGURIDAD.rol) {
      throw redirect("/seguridad/modulo");
    }
    throw redirect("/login");
  }

  const [losasData, disciplinasData, configData, ocupadosData, bloqueadosData] =
    await Promise.all([
      api.get("/losas", request),
      api
        .get("/disciplinas/activas", request)
        .catch(() => api.get("/disciplinas/", request).catch(() => ({ data: [] }))),
      api.get("/configuracion", request),
      api.get("/permisos/bloqueados-detalle", request),
      api.get("/dias-bloqueados/", request),
    ]).catch((error: unknown) => {
      if (error instanceof Response) throw error;
      throw disponibilidadNoConfirmada(request);
    });

  const losasAll = (losasData as { data?: unknown } | null)?.data ?? losasData;
  const ocupados = (ocupadosData as { data?: unknown } | null)?.data ?? ocupadosData;
  if (!Array.isArray(losasAll) || !Array.isArray(ocupados) || !Array.isArray(bloqueadosData)) {
    throw disponibilidadNoConfirmada(request);
  }
  const losas = (losasAll as Losa[]).filter((l) => !l.estado || l.estado === "Disponible");

  const disciplinasRaw = (((disciplinasData as Record<string, unknown>)?.data ||
    disciplinasData ||
    []) as Disciplina[]);

  const disciplinas = Array.isArray(disciplinasRaw)
    ? disciplinasRaw.filter((d) => !d.estado || d.estado === "Activo")
    : [];

  const config = ((configData as { data?: Config } | null)?.data ?? configData) as Config | null;
  const apertura = segundosDelDia(config?.hora_min_apertura);
  const cierre = segundosDelDia(config?.hora_max_apertura);
  if (apertura === null || cierre === null || cierre <= apertura) throw disponibilidadNoConfirmada(request);

  const primerTurno = Math.ceil(apertura / 3600);
  const finTurnos = Math.floor(cierre / 3600);
  const horarios = Array.from({ length: Math.max(0, finTurnos - primerTurno) }, (_, indice) => {
    const hora = primerTurno + indice;
    return String(hora).padStart(2, "0") + ":00 - " + String(hora + 1).padStart(2, "0") + ":00";
  });
  const bloqueados = (bloqueadosData as { fecha: string }[]).map((dia) => fechaCivil(dia.fecha));
  const fechaHoy = campusDate.format(new Date());
  const consulta = new URL(request.url).searchParams.get("fecha") ?? "";
  const civil = new Date(consulta + "T12:00:00Z");
  const fechaInicial = /^\d{4}-\d{2}-\d{2}$/.test(consulta) && consulta >= fechaHoy
    && !Number.isNaN(civil.getTime()) && civil.toISOString().slice(0, 10) === consulta
    ? consulta
    : fechaHoy;

  return data(
    {
      user,
      losas,
      disciplinas,
      horarios,
      fechaHoy,
      fechaInicial,
      bloqueados,
      ocupados: ocupados as Ocupado[],
    },
    { headers: responseHeadersWithCookies(request) }
  );
}

export async function action({ request }: ActionFunctionArgs) {
  const user = await requireAuth(request);
  if (user.tipo !== ROLES.USUARIO.tipo) {
    throw new Response("No autorizado", { status: 403 });
  }

  const fd = await request.formData();
  const intent = fd.get("intent") as string;

  if (intent === "reservar") {
    try {
      const tipo = fd.get("tipo") as string;
      const detalles = JSON.parse(fd.get("detalles") as string);
      const documento = fd.get("documento") as File | null;

      if (tipo === "Especial" && (!documento || !esPdfValido(documento))) {
        return data(
          { ok: false, error: `Adjunta un documento PDF válido (máx. ${MAX_PDF_MB} MB).` },
          { status: 400, headers: responseHeadersWithCookies(request) }
        );
      }

      const detallesNorm = detalles.map((d: Record<string, unknown>) => ({
        ...d,
        hora_inicio:
          String(d.hora_inicio).length === 5
            ? `${d.hora_inicio}:00`
            : d.hora_inicio,
        hora_fin:
          String(d.hora_fin).length === 5 ? `${d.hora_fin}:00` : d.hora_fin,
      }));

      if (tipo === "Normal") {
        await api.post("/permisos", request, {
          tipo: "Normal",
          id_u: user.id,
          duracion_t: detallesNorm.length,
          detalles: detallesNorm,
        });
      } else {
        const formData = new FormData();
        formData.append("tipo", "Especial");
        formData.append("id_u", String(user.id));
        formData.append("duracion_t", String(detallesNorm.length));
        formData.append("detalles", JSON.stringify(detallesNorm));
        if (documento && documento.size > 0) {
          formData.append("documento", documento);
        }
        await api.postForm("/permisos", request, formData);
      }

      return data({ ok: true }, { headers: responseHeadersWithCookies(request) });
    } catch (err) {
      if (err instanceof Response) throw err;
      const normalized = normalizeReservationApiError(err, "No se pudo realizar la reserva");
      return data(
        {
          ok: false,
          error: normalized.payload.message,
          code: normalized.payload.code,
          details: normalized.payload.details,
          conflicts: normalized.payload.conflicts,
        },
        { status: normalized.status, headers: responseHeadersWithCookies(request) }
      );
    }
  }

  return data({ ok: false, error: "Operación no válida" }, { status: 400 });
}

export function ErrorBoundary() {
  const error = useRouteError();
  const revalidator = useRevalidator();
  if (!isRouteErrorResponse(error) || error.status !== 503) throw error;

  return (
    <div className="bg-white rounded-2xl p-5 md:p-6 border border-slate-200/80 shadow-xs max-w-7xl mx-auto space-y-3">
      <h1 className="text-3xl font-bold text-slate-900">Horarios y Disponibilidad</h1>
      <p role="alert" className="text-sm text-slate-600">{error.data}</p>
      <Button type="button" loading={revalidator.state === "loading"} onClick={() => revalidator.revalidate()}>
        Volver a consultar
      </Button>
    </div>
  );
}

export default function HorarioPublic() {
  const navigate = useNavigate();
  const { losas, disciplinas, horarios, ocupados, fechaHoy, fechaInicial, bloqueados } = useLoaderData<typeof loader>();
  const { revalidate } = useRevalidator();

  const [tipoPermiso, setTipoPermiso] = useState<"Normal" | "Especial">(fechaInicial > fechaHoy ? "Especial" : "Normal");
  const [fecha, setFecha] = useState(fechaInicial);
  const [seleccionados, setSeleccionados] = useState<Seleccion[]>([]);
  const [showModal, setShowModal] = useState(false);
  const [documento, setDocumento] = useState<File | null>(null);
  const [loading, setLoading] = useState(false);
  const diaBloqueado = bloqueados.includes(fecha);

  const getDisciplinaNombre = (id_d: number) =>
    disciplinas.find((x) => x.id_d === id_d)?.nombre || "";

  const getEstadoHorario = (losaId: number, horario: string) => {
    if (diaBloqueado) return "Bloqueado";
    const [horaInicio, horaFin] = horario.split(" - ");
    const ocupado = ocupados.find(
      (o) =>
        o.id_l === losaId &&
        fechaCivil(o.fecha) === fecha &&
        o.hora_inicio.substring(0, 8) < `${horaFin}:00` &&
        o.hora_fin.substring(0, 8) > `${horaInicio}:00`
    );
    if (ocupado?.tipo === "Especial" && ocupado.estado === "Pendiente") {
      return "Pendiente";
    }
    if (ocupado) return "Ocupado";

    if (fecha === fechaHoy) {
      if (new Date() > new Date(`${fecha}T${horaInicio}:00-05:00`)) {
        return "Expirado";
      }
    }
    return "Disponible";
  };

  const handleTipoPermisoChange = (tipo: "Normal" | "Especial") => {
    setTipoPermiso(tipo);
    if (tipo === "Normal") setFecha(fechaHoy);
    setSeleccionados([]);
  };

  const toggleEstado = (losaId: number, horario: string) => {
    const estado = getEstadoHorario(losaId, horario);
    if (estado !== "Disponible") return;

    if (tipoPermiso === "Normal") {
      setSeleccionados([{ losaId, horario }]);
      setShowModal(true);
    } else {
      const yaSel = seleccionados.some(
        (s) => s.losaId === losaId && s.horario === horario
      );
      setSeleccionados((prev) =>
        yaSel
          ? prev.filter((s) => !(s.losaId === losaId && s.horario === horario))
          : [...prev, { losaId, horario }]
      );
    }
  };

  const confirmarReserva = async () => {
    if (tipoPermiso === "Especial" && (!documento || !esPdfValido(documento))) {
      Swal.fire({
        icon: "warning",
        title: "PDF requerido",
        text: `Adjunta el archivo PDF de justificación (máx. ${MAX_PDF_MB} MB).`,
      });
      return;
    }

    setLoading(true);

    const fd = new FormData();
    fd.append("intent", "reservar");
    fd.append("tipo", tipoPermiso);
    fd.append(
      "detalles",
      JSON.stringify(
        seleccionados.map((sel) => {
          const [hora_inicio, hora_fin] = sel.horario.split(" - ");
          return {
            id_l: sel.losaId,
            fecha,
            hora_inicio,
            hora_fin,
            duracion: 1,
          };
        })
      )
    );
    if (documento) fd.append("documento", documento);

    try {
      const res = await fetch("/api/reservas", { method: "POST", body: fd });
      const result = (await res.json().catch(() => ({}))) as ReservationErrorPayload & {
        ok?: boolean;
      };

      if (!res.ok || result.ok === false) {
        const error = new Error(reservationErrorMessage(result)) as Error & { code?: string };
        error.code = result.code;
        throw error;
      }

      Swal.fire({
        icon: "success",
        title: tipoPermiso === "Normal" ? "Reserva Exitosa" : "Solicitud Enviada",
        text:
          tipoPermiso === "Normal"
            ? "Tu reserva quedó confirmada."
            : "Tu solicitud está en revisión.",
      });

      setSeleccionados([]);
      setDocumento(null);
      await revalidate();
    } catch (err) {
      const reservationError = err as Error & { code?: string };
      if (reservationError.code === "RESERVATION_RESTRICTED") {
        void showReservationRestriction(() => void navigate("/mi-situacion"));
        return;
      }
      void Swal.fire({
        toast: true,
        position: "top-end",
        icon: "error",
        title: reservationErrorTitle(reservationError.code),
        text: reservationError.message || "Error al registrar la reserva.",
        showConfirmButton: false,
        showCloseButton: true,
      });
    } finally {
      setLoading(false);
      setShowModal(false);
    }
  };

  const courtColumns = losas.map((losa) => ({ ...losa, disciplina: getDisciplinaNombre(losa.id_d) }));

  return (
    <div className="space-y-5 max-w-7xl mx-auto pb-10">
      {/* ─── Encabezado Principal ───────────────────────────────── */}
      <div className="bg-white rounded-2xl p-5 md:p-6 border border-slate-200/80 shadow-xs flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div className="space-y-1">
          <h1 className="flex items-center gap-2 text-3xl font-bold text-slate-900">
            <FaCalendarCheck size={19} className="text-[#1B6EB6]" aria-hidden="true" />
            Horarios y Disponibilidad
          </h1>
          <p className="text-sm text-slate-600">
            Consulta los turnos de las losas deportivas y elige una franja libre.
          </p>
        </div>

        {/* Resumen dinámico de selección para Permiso Especial */}
        {tipoPermiso === "Especial" && seleccionados.length > 0 ? (
          <div className="flex items-center gap-3 bg-linear-to-r from-blue-500 to-indigo-600 p-2.5 px-4 rounded-xl text-white shadow-md">
            <div>
              <p className="text-[11px] text-blue-100 font-medium">Bloques marcados</p>
              <p className="text-base font-black leading-none">{seleccionados.length} {seleccionados.length === 1 ? "hora" : "horas"}</p>
            </div>
            <button
              type="button"
              onClick={() => setShowModal(true)}
              className="px-4 py-2 rounded-lg bg-white text-[#1B6EB6] font-bold text-xs hover:bg-blue-50 transition-all shadow-xs cursor-pointer active:scale-95"
            >
              Continuar solicitud →
            </button>
          </div>
        ) : (
          <Link to={"/predicciones?" + new URLSearchParams({ fecha })} className="inline-flex min-h-10 w-fit items-center gap-2 rounded-lg border border-blue-200 bg-blue-50 px-3 text-sm font-semibold text-blue-800 hover:bg-blue-100">
            <FaChartLine aria-hidden="true" /> Ver predicción de ocupación
          </Link>
        )}
      </div>

      {!diaBloqueado && (
        <Recommendations key={`${fecha}:${tipoPermiso}`} date={fecha} kind={tipoPermiso}
          disciplines={disciplinas} select={toggleEstado} />
      )}

      {/* ─── Panel de Configuración de Filtros ──────────────────── */}
      <div className="bg-white rounded-2xl p-5 border border-slate-200/80 shadow-xs space-y-4">
        <div className="grid grid-cols-1 md:grid-cols-12 gap-4 items-center">
          {/* Selector de Modalidad */}
          <div className="md:col-span-6">
            <label className="block text-[11px] font-bold uppercase tracking-wider text-slate-400 mb-1.5">
              Tipo de Reserva
            </label>
            <div className="grid grid-cols-2 p-1 bg-slate-100/90 rounded-xl border border-slate-200/70">
              <button
                type="button"
                aria-pressed={tipoPermiso === "Normal"}
                onClick={() => handleTipoPermisoChange("Normal")}
                className={`flex items-center justify-center gap-2 py-2 px-3 rounded-lg text-xs font-bold transition-all cursor-pointer ${
                  tipoPermiso === "Normal"
                    ? "bg-white text-slate-900 shadow-xs border border-slate-200/60"
                    : "text-slate-500 hover:text-slate-800"
                }`}
              >
                <FaFutbol className={tipoPermiso === "Normal" ? "text-[#1B6EB6]" : "text-slate-400"} />
                <span>Reserva Normal</span>
              </button>
              <button
                type="button"
                aria-pressed={tipoPermiso === "Especial"}
                onClick={() => handleTipoPermisoChange("Especial")}
                className={`flex items-center justify-center gap-2 py-2 px-3 rounded-lg text-xs font-bold transition-all cursor-pointer ${
                  tipoPermiso === "Especial"
                    ? "bg-white text-slate-900 shadow-xs border border-slate-200/60"
                    : "text-slate-500 hover:text-slate-800"
                }`}
              >
                <FaShieldAlt className={tipoPermiso === "Especial" ? "text-indigo-600" : "text-slate-400"} />
                <span>Permiso Especial</span>
              </button>
            </div>
          </div>

          {/* Selector de Fecha */}
          <div className="md:col-span-6">
            <label htmlFor="fecha-reserva" className="block text-[11px] font-bold uppercase tracking-wider text-slate-400 mb-1.5">
              Fecha de Reserva {tipoPermiso === "Normal" && <span className="text-slate-400 font-normal lowercase">(solo día de hoy)</span>}
            </label>
            <div className="relative">
              <input
                id="fecha-reserva"
                type="date"
                value={fecha}
                onChange={(e) => {
                  if (tipoPermiso === "Especial" && e.target.value >= fechaHoy) {
                    setFecha(e.target.value);
                    setSeleccionados([]);
                  }
                }}
                min={fechaHoy}
                disabled={tipoPermiso === "Normal"}
                className="w-full pl-3.5 pr-10 py-2.5 bg-slate-50 border border-slate-200/90 text-slate-800 rounded-xl text-xs font-semibold focus:outline-none focus:border-[#1B6EB6] focus:ring-2 focus:ring-[#1B6EB6]/10 disabled:bg-slate-100 disabled:text-slate-400 disabled:cursor-not-allowed transition-all"
              />
              <FaCalendarAlt className="absolute right-3.5 top-1/2 -translate-y-1/2 text-slate-400 pointer-events-none text-xs" />
            </div>
          </div>
        </div>

        {/* ─── Leyenda Moderna con diseño pill ───────────────────── */}
        <div className="pt-3 border-t border-slate-100 flex flex-wrap items-center justify-between gap-3 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[11px] font-bold uppercase tracking-wider text-slate-400 mr-1">
              Estados:
            </span>
            <div className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-emerald-50 text-slate-900 border border-emerald-300 font-bold text-[11px]">
              <span className="w-2 h-2 rounded-full bg-emerald-500" />
              <span>Disponible</span>
            </div>
            <div className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-rose-50 text-slate-900 border border-rose-200 font-bold text-[11px]">
              <span className="w-2 h-2 rounded-full bg-rose-500" />
              <span>Ocupado</span>
            </div>
            <div className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-amber-50 text-slate-900 border border-amber-300 font-bold text-[11px]">
              <span className="w-2 h-2 rounded-full bg-amber-500" />
              <span>En Revisión</span>
            </div>
            <div className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-slate-100 text-slate-900 border border-slate-300 font-bold text-[11px]">
              <span className="w-2 h-2 rounded-full bg-slate-400" />
              <span>Pasado</span>
            </div>
            <div className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-emerald-600 text-white border border-emerald-700 font-bold text-[11px]">
              <FaCheck size={9} aria-hidden="true" />
              <span>Seleccionado</span>
            </div>
          </div>

          <div className="text-[11px] text-slate-400 flex items-center gap-1.5">
            <FaInfoCircle className="text-slate-400" />
            <span>Haz clic en un bloque verde para reservar</span>
          </div>
        </div>
      </div>

      {diaBloqueado ? (
        <p role="status" className="rounded-xl border border-amber-300 bg-amber-50 p-5 text-sm text-amber-900">
          Las reservas están cerradas para esta fecha. Elige otro día.
        </p>
      ) : courtColumns.length === 0 ? (
        <p role="status" className="rounded-xl border border-dashed border-slate-300 bg-white p-5 text-sm text-slate-600">
          No hay losas disponibles para consultar.
        </p>
      ) : (
        <CourtGrid label="Horarios de reservas por hora y losa" courts={courtColumns} intervals={horarios}
          cell={(losa, horario) => {
            const estado = getEstadoHorario(losa.id_l, horario);
            const elegido = seleccionados.some((s) => s.losaId === losa.id_l && s.horario === horario);
            if (estado === "Disponible") {
              return (
                <button
                  type="button"
                  aria-pressed={elegido}
                  aria-label={`${elegido ? "Elegido" : "Libre"} · ${losa.nombre} · ${horario}`}
                  className={`${gridCell} cursor-pointer transition ${elegido ? gridTones.selected : gridTones.green + " hover:shadow-[inset_0_0_0_2px_#059669]"}`}
                  onClick={() => toggleEstado(losa.id_l, horario)}
                >
                  <FaCheck aria-hidden="true" />
                  {elegido ? "Elegido" : "Libre"}
                </button>
              );
            }

            const status = {
              Ocupado: { label: "Ocupado", tone: gridTones.red, Icon: FaTimes },
              Pendiente: { label: "En revisión", tone: gridTones.amber, Icon: FaClock },
              Expirado: { label: "Pasado", tone: gridTones.neutral, Icon: FaClock },
              Bloqueado: { label: "Bloqueado", tone: gridTones.neutral, Icon: FaTimes },
            }[estado];
            return (
              <span className={gridCell + " " + status.tone}>
                <status.Icon aria-hidden="true" />
                {status.label}
              </span>
            );
          }}
        />
      )}

      {/* Modal de confirmación simple */}
      <Modal
        open={showModal}
        onClose={() => {
          setShowModal(false);
          if (tipoPermiso === "Normal") setSeleccionados([]);
        }}
        title={tipoPermiso === "Normal" ? "Confirmar Reserva" : "Permiso Especial"}
        size="md"
      >
        <div className="space-y-3 text-xs">
          <div className="p-3 bg-slate-50 rounded-lg border border-slate-200 space-y-1.5">
            <div className="flex justify-between">
              <span className="text-slate-500">Fecha:</span>
              <span className="font-bold text-slate-800">{fecha}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-500">Bloques:</span>
              <span className="font-bold text-[#1B6EB6]">{seleccionados.length}</span>
            </div>
            <div className="pt-1 border-t border-slate-200">
              {seleccionados.map((s) => (
                <div key={`${s.losaId}-${s.horario}`} className="flex justify-between py-0.5">
                  <span>{losas.find((l) => l.id_l === s.losaId)?.nombre}</span>
                  <span className="font-mono text-slate-600">{s.horario}</span>
                </div>
              ))}
            </div>
          </div>

          {tipoPermiso === "Especial" && (
            <div className="space-y-1">
              <label htmlFor="modal-documento" className="block font-bold text-slate-700">
                Documento PDF *
              </label>
              <input
                id="modal-documento"
                type="file"
                accept=".pdf,application/pdf"
                onChange={(e) => {
                  const archivo = e.target.files?.[0] || null;
                  if (archivo && !esPdfValido(archivo)) {
                    e.target.value = "";
                    setDocumento(null);
                    Swal.fire({
                      icon: "warning",
                      title: "Archivo inválido",
                      text: `Solo PDF hasta ${MAX_PDF_MB} MB.`,
                    });
                    return;
                  }
                  setDocumento(archivo);
                }}
                disabled={loading}
                className="w-full px-2 py-1.5 bg-white border border-slate-200 rounded-lg text-xs"
              />
            </div>
          )}

          <div className="flex justify-end gap-2 pt-2 border-t border-slate-100">
            <Button
              type="button"
              variant="secondary"
              disabled={loading}
              onClick={() => {
                setShowModal(false);
                if (tipoPermiso === "Normal") setSeleccionados([]);
              }}
            >
              Cancelar
            </Button>
            <Button
              type="button"
              loading={loading}
              disabled={loading || (tipoPermiso === "Especial" && !documento)}
              onClick={confirmarReserva}
            >
              Confirmar
            </Button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
