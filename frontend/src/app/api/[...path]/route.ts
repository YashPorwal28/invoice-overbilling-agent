import { apiPath, readLimited, sameOrigin } from "@/lib/proxy";

const REQUEST_HEADERS = ["content-type", "idempotency-key", "accept"];
const RESPONSE_HEADERS = ["content-type", "content-disposition", "cache-control"];

async function forward(request: Request, context: RouteContext<"/api/[...path]">) {
  const path = apiPath((await context.params).path);
  if (!path) return Response.json({ detail: "Not found." }, { status: 404 });

  const headers = new Headers();
  for (const name of REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }

  let body: Uint8Array<ArrayBuffer> | undefined;
  if (request.method === "POST") {
    if (!sameOrigin(request.headers.get("origin"), request.headers.get("host"))) {
      return Response.json({ detail: "Cross-origin request refused." }, { status: 403 });
    }
    headers.set("authorization", `Bearer ${process.env.API_TOKEN ?? ""}`);
    const read = await readLimited(request);
    if (!read) {
      return Response.json(
        { detail: "The request is too large. Files can be up to 5 MB." },
        { status: 413 },
      );
    }
    body = read;
  }

  const target = (process.env.API_URL ?? "http://127.0.0.1:8101") + path;
  let upstream: Response;
  try {
    upstream = await fetch(target + new URL(request.url).search, {
      method: request.method,
      headers,
      body,
      cache: "no-store",
      redirect: "manual",
    });
  } catch {
    return Response.json({ detail: "The checking service is not reachable." }, { status: 502 });
  }

  const replyHeaders = new Headers();
  for (const name of RESPONSE_HEADERS) {
    const value = upstream.headers.get(name);
    if (value) replyHeaders.set(name, value);
  }
  return new Response(upstream.body, { status: upstream.status, headers: replyHeaders });
}

export { forward as GET, forward as POST };
