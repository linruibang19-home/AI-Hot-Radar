import { createHmac, randomBytes, timingSafeEqual } from "node:crypto";
import { cookies, headers } from "next/headers";

export const operationsPath = "/admin/operations";
export const sessionPath = `${operationsPath}/session`;
export const sessionCookie = "ahr-operations";
export const sessionLifetime = 4 * 60 * 60;

const accessKeyPattern = /^[0-9a-f]{64}$/;

export function browserAccessConfig() {
  const accessKey = process.env.AHR_OPERATIONS_ACCESS_KEY?.trim();
  const viewerToken = process.env.AHR_ADMIN_VIEWER_TOKEN?.trim();
  if (!accessKey || !accessKeyPattern.test(accessKey) || !viewerToken || accessKey === viewerToken) return null;

  try {
    const url = new URL(process.env.PUBLIC_BASE_URL ?? "http://localhost:3000");
    const secure = url.protocol === "https:";
    if (!secure && (url.protocol !== "http:" || url.hostname !== "localhost")) return null;
    return { accessKey, viewerToken, origin: url.origin, secure };
  } catch {
    return null;
  }
}

export function matchesAccessKey(candidate: string | null, accessKey: string) {
  return candidate !== null && accessKeyPattern.test(candidate)
    && timingSafeEqual(Buffer.from(candidate, "hex"), Buffer.from(accessKey, "hex"));
}

function signature(payload: string, key: string) {
  return createHmac("sha256", Buffer.from(key, "hex"))
    .update("ahr-operations-browser-v1:")
    .update(payload)
    .digest("hex");
}

export function issueSession(accessKey: string, now = Date.now()) {
  const payload = `${Math.floor(now / 1000) + sessionLifetime}.${randomBytes(16).toString("hex")}`;
  return `${payload}.${signature(payload, accessKey)}`;
}

export function validSession(session: string | undefined, accessKey: string, now = Date.now()) {
  const match = session?.match(/^(\d{10})\.([0-9a-f]{32})\.([0-9a-f]{64})$/);
  if (!match) return false;
  const [, expiry, nonce, signed] = match;
  const current = Math.floor(now / 1000);
  const expiresAt = Number(expiry);
  if (expiresAt <= current || expiresAt > current + sessionLifetime) return false;
  return timingSafeEqual(Buffer.from(signed, "hex"), Buffer.from(signature(`${expiry}.${nonce}`, accessKey), "hex"));
}

export async function readOperationsAuthorization() {
  const bearer = (await headers()).get("authorization");
  if (bearer?.startsWith("Bearer ")) return bearer;

  const config = browserAccessConfig();
  if (!config) return null;
  const session = (await cookies()).get(sessionCookie)?.value;
  return validSession(session, config.accessKey) ? `Bearer ${config.viewerToken}` : null;
}
