export interface DemandSlot {
  id_l: number;
  losa: string;
  numero_l: string;
  fecha: string;
  hora_inicio: string;
  hora_fin: string;
  disponible: boolean;
  demanda: number | null;
  fuente: "modelo_real" | "frecuencia_historica" | "disponibilidad";
}

export interface Demand {
  mensaje: string;
  turnos: DemandSlot[];
}

export interface ReservationTurn {
  detalle_id: number;
  permiso_id: number;
  usuario_id: number;
  codigo: string;
  rol: string;
  losa: string;
  fecha: string;
  hora_inicio: string;
  hora_fin: string;
}

export interface SecurityTurn extends ReservationTurn {
  falta_id: number | null;
  evidencia: string | null;
}

export interface Absence extends ReservationTurn {
  falta_id: number;
  estado: "vigente" | "anulada";
  nombre: string | null;
  escuela: string | null;
  evidencia: string;
  registrado: string;
  registrado_por: string;
  correccion: { motivo: string; fecha: string; actor_id: number } | null;
}

export interface AbsenceReport {
  faltas: Absence[];
  hay_mas: boolean;
  padron_disponible: boolean;
  escuelas: string[];
  losas: { id: number; nombre: string }[];
  resumen: {
    vigentes: number;
    anuladas: number;
    por_escuela: { escuela: string; total: number }[];
    por_alumno: { codigo: string; nombre: string; escuela: string; total: number }[];
  };
}

export interface Measure {
  id: number;
  incidente_id: number;
  norma_id: number;
  tipo: string;
  estado: string;
  inicio: string;
  fin: string | null;
  motivo: string;
}

export interface Appeal {
  id: number;
  medida_id: number;
  texto: string;
  creado: string;
  decision: string | null;
  revisor_id: number | null;
  revisado: string | null;
}

export interface Case {
  id: number;
  usuario_id: number;
  codigo?: string;
  tipo: string;
  estado: string;
  ocurrido: string;
  gravedad: string | null;
  asistencia_id: number | null;
  evidencia: Record<string, unknown>;
}

export interface Decision {
  id: number;
  incidente_id: number;
  actor_id: number;
  accion: string;
  motivo: string;
  creado: string;
  datos: Record<string, unknown>;
}

export interface History {
  infracciones_validas: number;
  incidentes: Case[];
  medidas: Measure[];
  descargos: Appeal[];
  decisiones: Decision[];
}

export interface Policy {
  id: number;
  tipo: string;
  gravedad: string;
  medida: string;
  minimo_previas: number;
  maximo_horas: number | null;
  fundamento: string;
  criterio: string;
  aprobacion: string | null;
  aprobada: string | null;
  vigente: boolean;
  automatica: boolean;
}

export type Module = "demanda" | "anomalias" | "inasistencia";

export interface Version {
  version: string;
  modo: "demo" | "real";
  estado: string;
  algoritmo: string | null;
  activo: boolean;
  creado: string;
  evaluacion: {
    total: number;
    motivo?: string;
    prueba?: Record<string, number | unknown>;
    entrenamiento_elegido?: { n: number; inicio: string | null; fin: string | null };
    variables_historicas?: boolean;
    [key: string]: unknown;
  };
}

export interface ModelGroup {
  modulo: Module;
  activo: Version | null;
  versiones: Version[];
  compatible: boolean | null;
  predicciones_registradas: number;
}

export interface PracticeCase {
  id: number;
  fecha: string;
  cuenta: string | null;
  variables: Record<string, string | number>;
  objetivo: number;
  puntuacion: number;
}

export interface Demo {
  modo: "demo";
  version: string;
  umbrales: { umbral?: number; umbral_medio?: number; umbral_alto?: number };
  muestras: PracticeCase[];
}

export type WorkspaceView = "practica" | "operacion";



export interface Indicator {
  clave: string;
  valor: number;
}

export interface DashboardSummary {
  origen: "demostracion" | "institucional";
  inicio: string;
  fin: string;
  fecha_consulta?: string;
  error_consulta?: string;
  consulta?: Demand;
  por_hora?: Indicator[];
  por_losa?: Indicator[];
  por_solicitud?: Indicator[];
  casos?: { tipo: string; estado: string; cantidad: number }[];
  intentos?: number;
  revision_alertas?: Indicator[];
  por_resultado?: Indicator[];
}
