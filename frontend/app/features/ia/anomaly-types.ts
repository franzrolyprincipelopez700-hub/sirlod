export interface PermissionBlock {
  id_l: number;
  fecha: string;
  hora_inicio: string;
  hora_fin: string;
  estado: string;
  disciplina: string | null;
  ubicacion: string | null;
}

export interface CaseContext {
  incidente_id: number;
  antecedentes_validos: number;
  efectos_confirmacion: Partial<Record<"ordinaria" | "grave", { tipo: string; horas: number | null; norma_id: number }>>;
  verificacion: {
    accion: "solicitar_verificacion" | "verificar_inasistencia" | "inasistencia_no_acreditada";
    motivo: string;
    referencia: string | null;
    creado: string;
  } | null;
  antecedentes: { id: number; tipo: string; ocurrido: string; gravedad: string | null }[];
  alerta_origen: {
    id: number;
    ocurrido: string;
    evidencia: Record<string, unknown>;
  } | null;
  falta: {
    id: number;
    turno_id: number;
    permiso_id: number;
    permiso_estado: string;
    losa: string;
    fecha: string;
    hora_inicio: string;
    hora_fin: string;
    registrado: string;
    registrado_por: string;
    rol_registrador: string;
    registro: string;
    vigencia: "vigente" | "referencia_historica" | "no_vigente";
    tiene_documento: boolean;
    turno_concluido: boolean;
  } | null;
}
