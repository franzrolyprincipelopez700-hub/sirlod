import Swal from "sweetalert2";

export async function showReservationRestriction(openSituation: () => void) {
  const result = await Swal.fire({
    icon: "warning",
    title: "Reservas restringidas",
    text: "Consulta el motivo y presenta tu justificación desde Mi situación.",
    confirmButtonText: "Ir a Mi situación",
    showCancelButton: true,
    cancelButtonText: "Cerrar",
  });
  if (result.isConfirmed) openSituation();
}
