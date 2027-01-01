import { NextResponse, type NextRequest } from "next/server";
import { allowedHost } from "@/lib/proxy";

// No matcher: pages render records too, so every path is held to the same host names.
export function proxy(request: NextRequest) {
  if (allowedHost(request.headers.get("host"), process.env.ALLOWED_HOSTS)) {
    return NextResponse.next();
  }
  return Response.json({ detail: "This host name is not allowed." }, { status: 403 });
}
