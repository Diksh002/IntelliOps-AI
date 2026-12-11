# IntelliOps AI — Deployment Readiness Specification

**Audit Perspective:** Senior Application Security Engineer  
**Status:** Hardened with Next.js Server-Side Request Gateway for Private Deployment  
**Audit Level:** Phase 7A Verified Server-Side Request Architecture & Live Server Integration  
**Branch:** `main`  
**Base Commit:** `6910187`  
**Backend Tests:** 118 passed, 0 failed, 0 errors in 8.96s (includes 12 live server tests)  
**Frontend Checks:** `tsc` 0 errors, `lint` 0 warnings/errors, `build` 11 static pages & 2 dynamic gateway routes  
**Gateway Integration Tests:** 6/6 test groups passed in Node runtime (includes stream byte-bounding tests)  
**Live Server Tests:** 12/12 real HTTP requests verified against running Next.js & FastAPI instances  
**Deployment Verdict:** **CONDITIONAL PASS** (Private deployment only; strictly requires ingress access proxy for user session identity)

---

## 1. Overview and Deployment Posture

IntelliOps AI is an enterprise AI analytics, RAG knowledge retrieval, and machine learning sales forecasting application built on **FastAPI (Python 3.12)** and **Next.js 16 (React / TypeScript)**.

To support private enterprise deployments without exposing backend credentials to the browser or opening arbitrary proxy vectors, a minimal, secure **Server-Side Request Gateway** is implemented directly within the Next.js App Router.

> [!CRITICAL]
> **No Backend Credentials in Browser Bundles:**  
> - `NEXT_PUBLIC_API_KEY` has been completely eliminated from the codebase.
> - Client browser bundles contain **zero** backend credentials or service secrets.
> - The browser communicates with same-origin relative endpoints (`/api/...` and `/chat`).
> - The Next.js server-side runtime injects the trusted `BACKEND_API_KEY` when communicating across the private internal network with FastAPI.
> - The gateway strictly discards any client-supplied `X-API-Key` or untrusted authentication headers.

---

## 2. Actual Request Flow & Server-Side Gateway Architecture

```
                  USER BROWSER / CLIENT
                            │
               Same-origin relative requests
               (/api/stats, /chat, etc.)
               (NO secrets sent from browser)
                            │
                            ▼
    ┌─────────────────────────────────────────────────────────┐
    │          NEXT.JS SERVER-SIDE GATEWAY (Node.js)          │
    │        (frontend/src/lib/gateway.ts, route handlers)    │
    │                                                         │
    │  1. Route Allowlist: Strict regex matching (14 routes)  │
    │  2. Path Traversal Guard: Rejects '..' and '\' with 403 │
    │  3. Method Guard: Rejects non-permitted methods with 405 │
    │  4. Size Limiter: Rejects JSON >2MB, upload >25MB (413) │
    │  5. Byte-Level Meter: Cancels stream if chunks overflow │
    │  6. Header Sanitizer: Strips client X-API-Key & cookies │
    │  7. Credential Injector: Attaches server BACKEND_API_KEY│
    │  8. Timeout Enforcer: 15s upstream AbortSignal (504)    │
    │  9. Safe Error Handler: Masks upstream failures (502)   │
    │ 10. Fixed Destination: Strictly INTERNAL_BACKEND_URL    │
    └───────────────────────────┬─────────────────────────────┘
                                │
                 Internal network / localhost
                 With trusted X-API-Key header
                                │
                                ▼
    ┌─────────────────────────────────────────────────────────┐
    │              FASTAPI BACKEND SERVICE                    │
    │      (Port 8000, 127.0.0.1 or Private Internal VPC)     │
    │                                                         │
    │  * verify_api_key enforces X-API-Key with constant-time │
    │  * Fail-closed in production (startup check + 500 error)│
    │  * Isolated DB, AST-validated SQL, bounded PDF uploads  │
    └─────────────────────────────────────────────────────────┘
```

---

## 3. Verification of User Authentication at the Gateway

### 3.1. Gateway Architectural Scope
The Next.js gateway secures the **service credential boundary** between the Next.js server and the FastAPI backend. It does **NOT** authenticate end-user identity.

As verified empirically by `test_gateway_lacks_user_auth_and_requires_access_layer` in `test_live_server_integration.py`:
- Unauthenticated visitors directly reaching the Next.js frontend can invoke:
  * `/api/sql/query`
  * `/api/agents/execute`
  * `/api/documents/upload`
  * `/api/settings`
  * `/chat`
- Because the gateway injects the server-side `BACKEND_API_KEY`, FastAPI permits these requests.
- **Critical Architectural Reality:** The service API key is an internal service-to-service credential, **not user authentication**.

### 3.2. Mandatory Ingress Access Layer & Public Access Boundary Specification

> [!CRITICAL]
> **PUBLIC DEPLOYMENT IS PROHIBITED WITHOUT AUTHENTICATED INGRESS:**  
> IntelliOps AI possesses **zero built-in user authentication**. The internal Next.js server-side gateway injects `BACKEND_API_KEY` for service-to-service communication with FastAPI. This key authenticates the Next.js server, **not end users**.  
> Direct public exposure of the Next.js application or FastAPI backend without an external authenticated ingress access layer is strictly prohibited.  
> **Do not claim these controls are operational until they have actually been configured and tested by the deployment operator.**

#### 1. Ingress Authentication Scope (All Routes)
* **Full-Path Coverage:** The authenticated ingress proxy (e.g. Cloudflare Access, AWS Application Load Balancer with OIDC/Cognito, OAuth2-Proxy, or Nginx with HTTP Basic Auth) must protect **all** application paths:
  - Frontend UI pages: `/*` (dashboard, analytics, query, agents, documents, settings)
  - Gateway API routes: `/api/*` (including `/api/sql/query`, `/api/documents/upload`, `/api/agents/execute`, `/api/settings`)
  - Chat streaming handler: `/chat`
* **Forbidden Partial Protection:** Protecting only `/` while leaving `/api/*` or `/chat` unauthenticated is an invalid deployment configuration that allows unauthorized database queries and document ingestion.

#### 2. Network Isolation & Host Port Policy for FastAPI
* **Private Network Requirement:** FastAPI must reside exclusively on a private internal network or loopback interface (`127.0.0.1`). It must never have a public host port.
* **Host Binding vs Container Binding:**
  - *On bare-metal or single-VM deployments:* FastAPI must bind to `HOST=127.0.0.1` (loopback).
  - *In containerized deployments (Docker/Podman/K8s):* Binding to `0.0.0.0` *inside* an isolated container network is safe and standard, provided the backend container port (8000) is **never published** to the host's public network interface (i.e., omit `ports: "8000:8000"` or restrict to private internal networks).
* **Firewall Enforcements:** Direct external ingress to port 8000 must be dropped by host firewall (e.g. `ufw`, `iptables`, AWS Security Group).

#### 3. Ingress TLS Termination
* Public access must terminate TLS (HTTPS, port 443) at the ingress reverse proxy or load balancer.
* Traffic between the ingress proxy, Next.js, and FastAPI remains on isolated internal loops.

#### 4. Operator Verification Requirements
Prior to declaring any deployment production-ready, the deployment operator must empirically verify:
1. Direct external HTTP requests to FastAPI port 8000 fail or time out.
2. Unauthenticated requests to Next.js routes (`GET /`, `GET /api/stats`, `POST /api/sql/query`, `POST /chat`) are intercepted and rejected (HTTP 401/403/302) by the ingress proxy.
3. Only authenticated sessions with valid identity can reach the Next.js gateway and receive responses.

#### 5. Production vs Development Startup Separation
* **Auto-Reload Policy:** In production mode (`APP_ENV=production`), automatic reload is strictly disabled in code and cannot be overridden by CLI flags. Development reload remains available via the `--reload` CLI flag or `RELOAD=true`.
* **Configurable Network Interfaces:** Host binding and port are configurable via `HOST` and `PORT` environment variables, defaulting safely to `127.0.0.1` and `8000`.
* **Fail-Closed Service Authentication:** In production, missing or weak API keys (< 16 characters) trigger immediate startup rejection and HTTP 500 fail-closed errors at runtime. Client-provided `X-API-Key` headers are stripped by the gateway and cannot override server credentials.

---

## 4. Hard Upload Limits & Byte-Level Metering

The gateway enforces request size limits based on **actual stream bytes**, not solely on the `Content-Length` header:

### 4.1. Implementation (`readBoundedBody`)
```typescript
export async function readBoundedBody(
  bodyStream: ReadableStream<Uint8Array>,
  maxBytes: number
): Promise<{ buffer: Uint8Array | null; exceeded: boolean }> { ... }
```
- **Declared Oversized Fast-Path:** If `content-length` is present and exceeds `sizeLimit` (25 MB for `/api/documents/upload`, 2 MB for JSON), the gateway rejects with HTTP 413 immediately without reading a single byte.
- **Actual Byte-Level Metering:** If `content-length` is omitted (e.g. `Transfer-Encoding: chunked`), inaccurate, or spoofed smaller than the actual body:
  * The gateway reads stream chunks into an accumulator.
  * Cumulative byte count is checked on every chunk.
  * If `totalBytes > maxBytes`, the reader is **immediately cancelled** (`await reader.cancel()`), reading from the socket ceases, and HTTP 413 is returned.
  * **No Unbounded Buffering:** The gateway never buffers more than `maxBytes + 64KB` (the single overflow chunk that triggered the cancel), preventing memory exhaustion / DoS attacks.
- **Dual Defense-in-Depth:** The FastAPI backend independently enforces bounded 64KB chunk streaming and `MAX_UPLOAD_SIZE_BYTES=26214400`, ensuring protection even if upstream requests bypass the gateway.

### 4.2. Verified Byte-Bounding Scenarios
- [x] Oversized declared `Content-Length` rejected early with HTTP 413.
- [x] Missing `Content-Length` with oversized body stream aborted by byte meter with HTTP 413.
- [x] Spoofed small `Content-Length` (e.g. declared 100 bytes, sending 3 MB) detected and rejected with HTTP 413.
- [x] Infinite/chunked stream halted at chunk boundary without unbounded memory accumulation.
- [x] Multipart PDF upload at limit (25 MB) and JSON at limit (2 MB) accepted; above limit rejected.

---

## 5. Live Server Integration Verification (Running Next.js + FastAPI)

Direct live integration testing was performed using `backend/tests/test_live_server_integration.py`, which spawned:
- A real **FastAPI backend** instance (`uvicorn main:app --port 8095` with `APP_ENV=production` and `API_KEY`).
- A real **Next.js production server** instance (`node next start -p 3095` with `INTERNAL_BACKEND_URL` and `BACKEND_API_KEY`).
- Over-the-wire HTTP client requests (`httpx.Client`) targeting `http://127.0.0.1:3095`.

### 5.1. Verified Scenarios Through Live Running Next.js Server
1. **Dashboard & Statistics:** `GET http://127.0.0.1:3095/api/stats` returned HTTP 200 with real revenue and counts.
2. **Analytics:** `GET http://127.0.0.1:3095/api/analytics/summary` returned HTTP 200 with query counts and latencies.
3. **Chat:** `POST http://127.0.0.1:3095/chat` returned HTTP 200 with structured response and reasoning thoughts.
4. **SQL Query Execution:** `POST http://127.0.0.1:3095/api/sql/query` executed query on orders table, returning HTTP 200 with schema columns and rows.
5. **PDF Upload & Ingestion:** `POST http://127.0.0.1:3095/api/documents/upload` uploaded multipart PDF, returning HTTP 200 and document metadata.
6. **Agent Execution:** `POST http://127.0.0.1:3095/api/agents/execute` executed SQL agent, returning HTTP 200.
7. **Custom Agent Lifecycle:** Created, listed, and deleted custom agents via `POST`, `GET`, `DELETE` on `http://127.0.0.1:3095/api/agents/custom`.
8. **Settings Management:** `GET` and `POST` on `http://127.0.0.1:3095/api/settings` returned HTTP 200 and persisted settings.
9. **Direct FastAPI Rejection:** Direct HTTP requests to `http://127.0.0.1:8095/api/stats` without or with wrong `X-API-Key` were rejected with HTTP 401.
10. **Client Key Override Immunity:** Requests to Next.js server with `X-API-Key: attacker-override` succeeded with HTTP 200 because the gateway stripped the client key and injected the trusted server key.
11. **User Authentication Gap:** Empirically verified that requests without user auth reach FastAPI through the gateway, proving the ingress access layer requirement.

---

## 6. Comprehensive Endpoint Classification & Allowlist

The gateway enforces an exact allowlist of 14 permitted routes:

| Route Path | Permitted Methods | FastAPI Target | Classification | Size Limit |
|---|---|---|---|---|
| `stats` | `GET` | `/api/stats` | Protected | 2 MB |
| `documents` | `GET` | `/api/documents` | Protected | 2 MB |
| `documents/upload` | `POST` | `/api/documents/upload` | Protected | 25 MB |
| `agents/activity` | `GET` | `/api/agents/activity` | Protected | 2 MB |
| `agents/execute` | `POST` | `/api/agents/execute` | Protected | 2 MB |
| `agents/custom` | `GET`, `POST` | `/api/agents/custom` | Protected | 2 MB |
| `agents/custom/\d+` | `DELETE` | `/api/agents/custom/{id}` | Protected | 2 MB |
| `analytics/summary` | `GET` | `/api/analytics/summary` | Protected | 2 MB |
| `settings` | `GET`, `POST` | `/api/settings` | Protected | 2 MB |
| `history` | `GET` | `/api/history` | Protected | 2 MB |
| `sql/query` | `POST` | `/api/sql/query` | Protected | 2 MB |
| `ml/status` | `GET` | `/api/ml/status` | Public / Info | 2 MB |
| `health` | `GET` | `/health` | Public / Info | 2 MB |
| `chat` | `POST` | `/chat` | Protected | 2 MB |

Any request to an unlisted path (e.g. `/api/admin`, `/api/exec`, `/api/internal`) is immediately rejected with HTTP 403 at the gateway.

---

## 7. Environment Variables Configuration

### 7.1. Frontend Environment (`frontend/.env.local`)

| Variable | Scope | Required | Description |
|---|---|---|---|
| `INTERNAL_BACKEND_URL` | Server Only | Yes | Private backend URL (e.g. `http://127.0.0.1:8000` or `http://backend:8000`). Never exposed to browser. |
| `BACKEND_API_KEY` | Server Only | Yes (in Prod) | Service credential for FastAPI. Injected by gateway into `X-API-Key`. Minimum 16 characters in production. |
| `NEXT_PUBLIC_API_URL` | Client Bundle | No | Omit or leave empty in private deployments so requests route to same-origin gateway. |

### 7.2. Backend Environment (`backend/.env`)

| Variable | Scope | Required | Description |
|---|---|---|---|
| `APP_ENV` | Server | Yes | `production` for secure deployments; `development` for local testing. |
| `HOST` | Server | Yes | In private deployment, bind to `127.0.0.1` or internal VPC interface so FastAPI is not publicly accessible. |
| `PORT` | Server | Yes | Default `8000`. |
| `API_KEY` | Server | Yes (in Prod) | Shared service credential matching `BACKEND_API_KEY`. Must be >= 16 characters. |
| `ALLOWED_ORIGINS` | Server | Yes | Permitted CORS origins (e.g. `http://localhost:3000` or `https://intelliops.internal`). |
| `DATABASE_PATH` | Server | Yes | Path to SQLite database (defaults to `datascout.db`). |
| `MAX_UPLOAD_SIZE_BYTES` | Server | No | Default `26214400` (25 MB). |
| `OPENAI_API_KEY` | Server | Optional | Required for natural language SQL & conversational AI. |

---

## 8. Automated Test Verification Summary

1. **Full Backend Test Suite:**
   - **Command:** `.\venv\Scripts\python -m unittest discover -s tests -p "test_*.py"`
   - **Result:** **118 / 118 tests passed** (0 failures, 0 errors in 8.96s).
   - **Coverage:** Includes 12 live server-to-server integration tests (`test_live_server_integration.py`) and 14 gateway unit tests (`test_server_side_gateway.py`).

2. **Server-Side Gateway Integration Tests:**
   - **Command:** `node --experimental-strip-types test_gateway.mjs`
   - **Result:** **6 / 6 test groups passed**.
   - **Coverage:** Permitted route allowlist, method validation, path traversal rejection, Content-Length & actual byte bounding, stream cancellation, safe 502/504 error handling, header sanitization, and server credential injection.

3. **Frontend Compilation & Prerender:**
   - **TypeScript (`npx tsc --noEmit`):** 0 errors.
   - **Linter (`npm run lint`):** 0 warnings, 0 errors.
   - **Production Build (`npm run build`):** 11 static pages prerendered, 2 dynamic gateway handlers (`/api/[...path]`, `/chat`).

4. **Compiled Bundle Secret Audit:**
   - Automated file scanner inspected all `.js` bundles in `frontend/.next/static`. Zero occurrences of backend credentials or privileged keys found.

---

## 9. Final Security Verdict

**VERDICT: CONDITIONAL PASS**  
- **Approved For:** Private enterprise deployments, internal company intranets, and environments fronted by an authenticated ingress proxy (Cloudflare Access, AWS ALB + OIDC, VPN) with the Next.js server-side gateway handling the service boundary.
- **Strictly Prohibited From:** Direct public internet exposure without an upstream corporate identity provider (SSO/OIDC).
