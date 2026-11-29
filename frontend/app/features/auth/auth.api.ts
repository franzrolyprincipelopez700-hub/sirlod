import { getSetCookies } from "~/services/auth.server";
import { SERVER_API_BASE_URL } from "~/services/backend-url.server";

/**
 * Login unificado: el frontend detecta si es email o código
 * y llama al endpoint correcto del backend.
 * El backend devuelve los tokens en cookies httpOnly firmadas (Set-Cookie),
 * NO en el body. El body solo trae { message, user, expiresIn }.
 */
const REQUEST_TIMEOUT = 10000; // 10 segundos

/**
 * Envuelve una solicitud con timeout
 */
function fetchWithTimeout(
  url: string,
  options: RequestInit = {},
): Promise<Response> {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), REQUEST_TIMEOUT);

  return fetch(url, {
    ...options,
    signal: controller.signal,
  }).finally(() => clearTimeout(timeoutId));
}

export interface LoginResult {
  ok: boolean;
  status: number;
  data: {
    message?: string;
    code?: string;
    expiresIn?: number;
    user?: {
      id: number;
      nombre: string;
      tipo: "trabajador" | "usuario";
      rol: string;
      codigo?: string;
      email?: string;
    };
  };
  /** Set-Cookie del backend (accessToken + refreshToken httpOnly) */
  setCookies: string[];
}

export async function login(
  request: Request,
  identifier: string,
  password: string,
): Promise<LoginResult> {
  const isEmail = identifier.includes("@");
  const deviceCookie = request.headers.get("Cookie")?.split(";").map((cookie) => cookie.trim())
    .find((cookie) => cookie.startsWith("sirlod_login_device="));
  const headers = new Headers({ "Content-Type": "application/json" });
  if (deviceCookie) headers.set("Cookie", deviceCookie);

  try {
    const res = await fetchWithTimeout(
      `${SERVER_API_BASE_URL}/auth/login/${isEmail ? "trabajador" : "usuario"}`,
      {
        method: "POST",
        headers,
        body: JSON.stringify(isEmail ? { email: identifier, password } : { codigo: identifier, password }),
      },
    );
    const data = await res.json().catch(() => ({}));
    return { ok: res.ok, status: res.status, data, setCookies: getSetCookies(res) };
  } catch (error) {
    const timedOut = error instanceof Error && error.name === "AbortError";
    return {
      ok: false,
      status: 503,
      data: {
        message: timedOut
          ? "FastAPI tardó demasiado en responder. Vuelve a intentar el inicio de sesión."
          : "No se pudo conectar con FastAPI. Verifica que el servicio esté activo.",
      },
      setCookies: [],
    };
  }
}
