import {
  REVIEWER_COOKIE_NAME,
  signReviewerCookie,
} from "../../../../lib/investigations.server.mjs";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function POST(request: Request) {
  let body: { email?: string };
  try {
    body = await request.json();
  } catch {
    return Response.json({ error: "Invalid JSON payload." }, { status: 400, headers });
  }
  const email = typeof body?.email === "string" ? body.email.trim().toLowerCase() : "";
  if (!email || email.length > 160 || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
    return Response.json({ error: "A valid email address is required to sign in." }, { status: 400, headers });
  }
  const token = signReviewerCookie(email);
  const secureFlag = new URL(request.url).protocol === "https:" ? "; Secure" : "";
  const cookie = `${REVIEWER_COOKIE_NAME}=${encodeURIComponent(token)}; Path=/; HttpOnly; SameSite=Lax; Max-Age=86400${secureFlag}`;
  return Response.json(
    { ok: true, actor: email },
    { status: 200, headers: { ...headers, "Set-Cookie": cookie } }
  );
}

export async function DELETE() {
  const cookie = `${REVIEWER_COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0`;
  return Response.json(
    { ok: true },
    { status: 200, headers: { ...headers, "Set-Cookie": cookie } }
  );
}
