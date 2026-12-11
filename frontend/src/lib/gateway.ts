import { NextRequest, NextResponse } from "next/server.js";

// Strict path and method allowlist
export const PERMITTED_ROUTES: Array<{ pattern: RegExp; methods: string[] }> = [
  { pattern: /^stats$/, methods: ["GET"] },
  { pattern: /^documents$/, methods: ["GET"] },
  { pattern: /^documents\/upload$/, methods: ["POST"] },
  { pattern: /^agents\/activity$/, methods: ["GET"] },
  { pattern: /^agents\/execute$/, methods: ["POST"] },
  { pattern: /^agents\/custom$/, methods: ["GET", "POST"] },
  { pattern: /^agents\/custom\/\d+$/, methods: ["DELETE"] },
  { pattern: /^analytics\/summary$/, methods: ["GET"] },
  { pattern: /^settings$/, methods: ["GET", "POST"] },
  { pattern: /^history$/, methods: ["GET"] },
  { pattern: /^sql\/query$/, methods: ["POST"] },
  { pattern: /^ml\/status$/, methods: ["GET"] },
  { pattern: /^health$/, methods: ["GET"] },
  { pattern: /^health\/liveness$/, methods: ["GET"] },
  { pattern: /^health\/readiness$/, methods: ["GET"] },
  { pattern: /^chat$/, methods: ["POST"] },
];

// Upload policy: 10 MB maximum PDF file payload + 64 KB multipart/form-data envelope buffer
export const MAX_DOCUMENT_FILE_SIZE = 10 * 1024 * 1024; // 10,485,760 bytes (10 MB file payload)
export const MULTIPART_OVERHEAD_BUFFER = 64 * 1024;     // 65,536 bytes (64 KB boundary buffer)
export const MAX_UPLOAD_SIZE = MAX_DOCUMENT_FILE_SIZE + MULTIPART_OVERHEAD_BUFFER; // 10,551,296 bytes (10.06 MB)
export const MAX_JSON_SIZE = 2097152;    // 2 MB
export const GATEWAY_TIMEOUT_MS = 15000; // 15 seconds

export function applySecurityHeaders(headers: Headers, requestId: string): void {
  headers.set("X-Request-ID", requestId);
  headers.set("X-Content-Type-Options", "nosniff");
  headers.set("X-Frame-Options", "DENY");
  headers.set("Referrer-Policy", "strict-origin-when-cross-origin");
  headers.set("Permissions-Policy", "camera=(), microphone=(), geolocation=(), browsing-topics=()");
  headers.set("Strict-Transport-Security", "max-age=31536000; includeSubDomains; preload");
  if (!headers.has("Content-Security-Policy")) {
    headers.set(
      "Content-Security-Policy",
      "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self' https://localhost; frame-ancestors 'none'; base-uri 'self'; form-action 'self';"
    );
  }
}

export function validateRoute(path: string, method: string): { allowed: boolean; status?: number; error?: string } {
  // Normalize path (strip leading and trailing slashes)
  const normalized = path.replace(/^\/+|\/+$/g, "");

  // Prevent path traversal attempts
  if (normalized.includes("..") || normalized.includes("\\")) {
    return { allowed: false, status: 403, error: "Path traversal is strictly prohibited." };
  }

  const matchingRoute = PERMITTED_ROUTES.find((r) => r.pattern.test(normalized));
  if (!matchingRoute) {
    return {
      allowed: false,
      status: 403,
      error: `Forbidden: Path '${normalized}' is not in the permitted gateway route allowlist.`,
    };
  }

  if (!matchingRoute.methods.includes(method.toUpperCase())) {
    return {
      allowed: false,
      status: 405,
      error: `Method ${method} not permitted for path '${normalized}'.`,
    };
  }

  return { allowed: true };
}

/**
 * Reads a request body stream with hard byte-level bounding.
 * If the actual cumulative bytes exceed maxBytes, it cancels the reader immediately,
 * ceases reading from the socket, and returns { buffer: null, exceeded: true } without
 * unbounded memory accumulation.
 */
export async function readBoundedBody(
  bodyStream: ReadableStream<Uint8Array>,
  maxBytes: number
): Promise<{ buffer: Uint8Array | null; exceeded: boolean }> {
  const reader = bodyStream.getReader();
  const chunks: Uint8Array[] = [];
  let totalBytes = 0;

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (value && value.byteLength > 0) {
        totalBytes += value.byteLength;
        if (totalBytes > maxBytes) {
          // Immediately stop consuming to prevent memory exhaustion / DoS
          try {
            await reader.cancel("PAYLOAD_TOO_LARGE");
          } catch {
            // Ignore reader cancel exception
          }
          return { buffer: null, exceeded: true };
        }
        chunks.push(value);
      }
    }
  } catch (err: unknown) {
    if (String(err).includes("PAYLOAD_TOO_LARGE")) {
      return { buffer: null, exceeded: true };
    }
    throw err;
  }

  // Combine chunks into single contiguous Uint8Array
  const combined = new Uint8Array(totalBytes);
  let offset = 0;
  for (const chunk of chunks) {
    combined.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return { buffer: combined, exceeded: false };
}

export async function forwardToBackend(req: NextRequest, relativePath: string): Promise<NextResponse> {
  const clientRequestId = req.headers.get("x-request-id") || "";
  const isValidReqId = /^[a-zA-Z0-9_\-.]{8,64}$/.test(clientRequestId);
  const requestId = isValidReqId ? clientRequestId : crypto.randomUUID();

  const method = req.method.toUpperCase();
  const validation = validateRoute(relativePath, method);
  if (!validation.allowed) {
    const resHeaders = new Headers();
    applySecurityHeaders(resHeaders, requestId);
    return NextResponse.json(
      { error: validation.error, request_id: requestId },
      { status: validation.status || 403, headers: resHeaders }
    );
  }

  const isUpload = relativePath === "documents/upload";
  const sizeLimit = isUpload ? MAX_UPLOAD_SIZE : MAX_JSON_SIZE;

  // 1. Fast-path Content-Length header verification (reject declared oversized payloads before reading)
  const contentLength = req.headers.get("content-length");
  if (contentLength && parseInt(contentLength, 10) > sizeLimit) {
    const limitDesc = isUpload ? "10MB" : `${sizeLimit / (1024 * 1024)}MB`;
    const resHeaders = new Headers();
    applySecurityHeaders(resHeaders, requestId);
    return NextResponse.json(
      { error: `Payload too large. Declared size exceeds maximum allowed limit of ${limitDesc}.`, request_id: requestId },
      { status: 413, headers: resHeaders }
    );
  }

  // 2. Hard byte-level stream meter (handles missing/spoofed Content-Length and chunked transfers)
  let bodyBuffer: Uint8Array | null = null;
  if (method !== "GET" && method !== "HEAD" && req.body) {
    const { buffer, exceeded } = await readBoundedBody(req.body, sizeLimit);
    if (exceeded) {
      const limitDesc = isUpload ? "10MB" : `${sizeLimit / (1024 * 1024)}MB`;
      const resHeaders = new Headers();
      applySecurityHeaders(resHeaders, requestId);
      return NextResponse.json(
        { error: `Payload too large: request body exceeds maximum allowed limit of ${limitDesc}.`, request_id: requestId },
        { status: 413, headers: resHeaders }
      );
    }
    bodyBuffer = buffer;
  }

  // Resolve backend target strictly from server-side environment (cannot be overridden by client)
  const backendBaseUrl = (
    process.env.INTERNAL_BACKEND_URL ||
    process.env.BACKEND_URL ||
    "http://127.0.0.1:8000"
  ).replace(/\/+$/, "");

  // Map destination path: FastAPI routes /chat, /health, /health/liveness, /health/readiness at root, and business endpoints under /api/
  let destinationPath = relativePath;
  if (relativePath === "chat" || relativePath.startsWith("health")) {
    destinationPath = relativePath;
  } else if (!relativePath.startsWith("api/")) {
    destinationPath = `api/${relativePath}`;
  }

  const searchParams = req.nextUrl?.search || "";
  const destinationUrl = `${backendBaseUrl}/${destinationPath}${searchParams}`;

  // Build sanitized forward headers (strip client-supplied sensitive headers like X-API-Key, Cookie, Authorization)
  const forwardHeaders = new Headers();
  const contentType = req.headers.get("content-type");
  if (contentType) {
    forwardHeaders.set("Content-Type", contentType);
  }
  const accept = req.headers.get("accept");
  if (accept) {
    forwardHeaders.set("Accept", accept);
  }

  // Forward correlated request ID
  forwardHeaders.set("X-Request-ID", requestId);

  // Extract and forward verified client IP from trusted ingress proxy (Nginx)
  const rawForwarded = req.headers.get("x-forwarded-for");
  const rawRealIp = req.headers.get("x-real-ip");
  let verifiedClientIp = "127.0.0.1";
  if (rawForwarded) {
    verifiedClientIp = rawForwarded.split(",")[0].trim();
  } else if (rawRealIp) {
    verifiedClientIp = rawRealIp.trim();
  }
  forwardHeaders.set("X-Forwarded-For", verifiedClientIp);
  forwardHeaders.set("X-Real-IP", verifiedClientIp);

  // Inject trusted server-side credential (never read from or trusted by client)
  const backendApiKey =
    process.env.BACKEND_API_KEY ||
    process.env.API_KEY ||
    process.env.INTELLIOPS_API_KEY ||
    "";
  if (backendApiKey) {
    forwardHeaders.set("X-API-Key", backendApiKey);
  }

  try {
    const response = await fetch(destinationUrl, {
      method,
      headers: forwardHeaders,
      body: bodyBuffer as BodyInit | null,
      signal: AbortSignal.timeout(GATEWAY_TIMEOUT_MS),
    });

    const responseBlob = await response.blob();
    const resHeaders = new Headers();
    const resType = response.headers.get("content-type");
    if (resType) {
      resHeaders.set("Content-Type", resType);
    }
    applySecurityHeaders(resHeaders, requestId);

    return new NextResponse(responseBlob, {
      status: response.status,
      headers: resHeaders,
    });
  } catch (err: unknown) {
    const errorObj = err as { name?: string; message?: string };
    const errHeaders = new Headers();
    applySecurityHeaders(errHeaders, requestId);

    if (errorObj?.name === "TimeoutError") {
      return NextResponse.json(
        { error: "Gateway timeout: upstream service did not respond in time.", request_id: requestId },
        { status: 504, headers: errHeaders }
      );
    }
    return NextResponse.json(
      { error: "Bad gateway: failed to connect to internal backend service.", request_id: requestId },
      { status: 502, headers: errHeaders }
    );
  }
}
