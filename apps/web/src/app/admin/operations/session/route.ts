import { NextResponse } from "next/server";
import {
  browserAccessConfig, issueSession, matchesAccessKey, operationsPath, sessionCookie, sessionLifetime,
} from "@/features/operations/session";

const noStore = { "Cache-Control": "no-store" };
const maxFormBytes = 1024;

async function readForm(request: Request) {
  if (request.headers.get("content-type")?.split(";", 1)[0] !== "application/x-www-form-urlencoded") return null;
  if (!request.body || Number(request.headers.get("content-length")) > maxFormBytes) return null;
  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) return new URLSearchParams(Buffer.concat(chunks).toString("utf8"));
    size += value.length;
    if (size > maxFormBytes) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
}

export async function POST(request: Request) {
  const config = browserAccessConfig();
  if (!config) return new Response(null, { status: 503, headers: noStore });
  if (request.headers.get("origin") !== config.origin) {
    return new Response(null, { status: 403, headers: noStore });
  }

  const form = await readForm(request).catch(() => null);
  const intent = form?.get("intent");
  if (!form || (intent !== "login" && intent !== "logout")) {
    return new Response(null, { status: 400, headers: noStore });
  }

  const target = new URL(operationsPath, config.origin);
  if (intent === "login" && !matchesAccessKey(form.get("accessKey"), config.accessKey)) {
    target.searchParams.set("access", "denied");
    const response = NextResponse.redirect(target, 303);
    response.headers.set("Cache-Control", noStore["Cache-Control"]);
    return response;
  }

  const response = NextResponse.redirect(target, 303);
  response.headers.set("Cache-Control", noStore["Cache-Control"]);
  const login = intent === "login";
  response.cookies.set(sessionCookie, login ? issueSession(config.accessKey) : "", {
    httpOnly: true,
    secure: config.secure,
    sameSite: "strict",
    path: operationsPath,
    maxAge: login ? sessionLifetime : 0,
  });
  return response;
}
