# IntelliOps AI — Phase 8A: Deployment Readiness Audit & Architecture Assessment

**Target System:** IntelliOps AI (`C:\DayScout`)  
**Base Repository:** [https://github.com/Diksh002/IntelliOps-AI](https://github.com/Diksh002/IntelliOps-AI)  
**Base Checkpoint:** `6910187`  
**Phase:** Phase 8A ONLY (Audit & Architecture Planning)  
**Status:** Verification Complete — **VERDICT: CONDITIONALLY READY (Phase 8B Hardening Required)**  
**Audit Perspective:** Senior Application Security & Cloud Architecture Engineer  

---

## 1. Executive Summary & Verdict

### 1.1. Overall Deployment Verdict: CONDITIONALLY READY

IntelliOps AI is **CONDITIONALLY READY** for private enterprise and portfolio demonstration deployment. 

The application core is functionally sound, robustly tested, and well-isolated at the service layer:
* **Backend Unit & Regression Suite:** 134 passed / 134 run (100% passing across 10 test modules).
* **Phase 7B Functional Integrity Suite:** 16 passed / 16 run.
* **Next.js Gateway Node Integration Suite:** 6 passed / 6 run (14 routes, stream byte meters, path traversal guards).
* **Frontend Type & Code Quality:** TypeScript `tsc --noEmit` exited with 0 errors; ESLint exited with 0 errors.
* **Production Build:** Next.js production build (`next build`) succeeded with 10 static routes and 2 dynamic server routes.
* **Git Working Tree:** `git diff --check` clean with zero whitespace or merge conflict artifacts.

### 1.2. Mandatory Deployment Constraints & Blockers

> [!CRITICAL]
> **NO BUILT-IN USER AUTHENTICATION:**  
> IntelliOps AI possesses **zero built-in user authentication** (no login screen, no user identity database, no session cookies, no OAuth/JWT validation).  
> The internal Next.js gateway (`frontend/src/lib/gateway.ts`) injects `BACKEND_API_KEY` to authenticate gateway-to-FastAPI service communication. **This service API key is NOT user authentication.**  
> Any client that reaches the Next.js port can execute arbitrary permitted analytical SQL queries, trigger agents, upload documents, and modify settings.  
> **Mandatory Security Rule:** Direct public exposure of the Next.js frontend or FastAPI backend without an external authenticated ingress access layer (e.g. Reverse Proxy with HTTP Basic Auth, Cloudflare Access, or VPN) is **STRICTLY PROHIBITED**.

### 1.3. Summary Risk Matrix

| Severity | Count | Summary Areas |
| :--- | :---: | :--- |
| **P0 (Critical Blocker)** | 2 | Lack of ingress user authentication; Unsafe `0.0.0.0` FastAPI host binding in default startup scripts. |
| **P1 (Required Pre-Deploy)** | 4 | Incomplete backend dependency manifest (`requirements.txt`); SQLite missing WAL mode & busy timeout; Ephemeral storage data loss risk; Dangling in-memory background tasks. |
| **P2 (Important Improvement)** | 3 | Discrepancy between root and backend `datascout.db` files; Missing frontend `"test"` script in `package.json`; Incomplete README deployment instructions. |
| **P3 (Optional Polish)** | 2 | Deprecated `@app.on_event("startup")` lifecycle warning; Obsolete legacy deployment guides (`backend/DEPLOYMENT.md`, `backend/AZURE_DEPLOYMENT.md`). |

---

## 2. Verified Current Architecture & Request Flow

### 2.1. Request Flow Diagram

```
                        PUBLIC INTERNET
                               │
                       [ BLOCKED BY DEFAULT ]
                               │
                               ▼
        ┌────────────────────────────────────────────────────────┐
        │        AUTHENTICATED INGRESS LAYER (REQUIRED)          │
        │    (Nginx Reverse Proxy / Caddy / Cloudflare Access)   │
        │                                                        │
        │  * Enforces user identity (SSO / HTTP Basic Auth)      │
        │  * Terminates TLS (HTTPS 443)                          │
        │  * Protects both frontend pages (/*) & gateway (/api)  │
        └──────────────────────────┬─────────────────────────────┘
                                   │ Authenticated session
                                   ▼
        ┌────────────────────────────────────────────────────────┐
        │            NEXT.JS APPLICATION & GATEWAY               │
        │       Port 3000 (Node.js runtime / App Router)         │
        │                                                        │
        │  * Browser interacts with same-origin relative paths   │
        │    (/api/stats, /api/documents, /chat, etc.)           │
        │  * Zero secrets bundled into client JavaScript         │
        │  * NEXT_PUBLIC_API_URL is empty (same-origin routing)  │
        │  * Strict Route Allowlist (14 permitted patterns)      │
        │  * Path Traversal Guard (rejects '..' and '\' - 403)   │
        │  * Hard Bounded Stream Meter (10MB upload, 2MB JSON)   │
        │  * Strips incoming client X-API-Key and Cookie headers │
        │  * Injects server-side BACKEND_API_KEY credential      │
        │  * 15s Upstream Timeout Enforcer (504 on timeout)      │
        │  * Safe Error Masking (502 on upstream disconnect)     │
        └──────────────────────────┬─────────────────────────────┘
                                   │ Private internal network / localhost
                                   │ With trusted X-API-Key header
                                   ▼
        ┌────────────────────────────────────────────────────────┐
        │                FASTAPI BACKEND SERVICE                 │
        │              Port 8000 (127.0.0.1 or VPC)              │
        │                                                        │
        │  * Bound strictly to private interface (NOT 0.0.0.0)   │
        │  * verify_api_key enforces constant-time key check     │
        │  * Fails closed in production (min 16 chars required)  │
        │  * Health & ML status endpoints unauthenticated        │
        │  * Read-only SQLite AST-validated query execution      │
        │  * Document upload verification (%PDF- magic bytes)    │
        └──────────────┬──────────────────────────┬──────────────┘
                       │                          │
                       ▼                          ▼
        ┌─────────────────────────────┐  ┌─────────────────────────┐
        │     PERSISTENT STORAGE      │  │   EXTERNAL SERVICES     │
        │                             │  │                         │
        │  * SQLite (datascout.db)    │  │  * OpenAI API (GPT-4o)  │
        │  * PDF Reports (reports/)   │  │  * Pinecone Vector DB   │
        │  * ML Models (artifacts/)   │  │  (Graceful fallbacks)   │
        └─────────────────────────────┘  └─────────────────────────┘
```

### 2.2. Port and Process Bindings

| Process | Runtime | Port | Interface Binding | Visibility |
| :--- | :--- | :---: | :--- | :--- |
| **Next.js** | Node.js 20+ | `3000` | `127.0.0.1` or internal container network | Ingress Proxy Only |
| **FastAPI** | Python 3.12 (Uvicorn) | `8000` | `127.0.0.1` or internal container network | Next.js Server Gateway Only |
| **Ingress Proxy** | Nginx / Caddy | `80` / `443` | `0.0.0.0` (Public IP) | Authenticated Users Only |

### 2.3. Service Authentication & Credential Boundary

* **Location of Backend:** The Next.js gateway reads `INTERNAL_BACKEND_URL` (defaults to `http://127.0.0.1:8000`). It is resolved purely server-side in `frontend/src/lib/gateway.ts:141-145` and cannot be modified or influenced by browser clients.
* **Credential Injection:** The Next.js gateway reads `BACKEND_API_KEY` from process environment variables and injects `X-API-Key` into outbound fetch headers (`gateway.ts:170-177`).
* **Header Sanitization:** The gateway explicitly creates a fresh `Headers` collection, copying only `Content-Type` and `Accept`, stripping any client-supplied `X-API-Key`, `Cookie`, or `Authorization` headers (`gateway.ts:158-168`).
* **Backend Validation:** FastAPI's `verify_api_key` (`backend/main.py:30-65`) uses `secrets.compare_digest(api_key, expected_key)` for constant-time comparison to protect against timing attacks. In production (`APP_ENV=production`), missing or weak keys immediately fail closed.
* **Zero Client Secret Leakage:** Thorough grep searches across all source code, templates, and bundles confirm `NEXT_PUBLIC_API_KEY` has been completely eliminated. No secret credentials appear in client JavaScript bundles.

---

## 3. Repository Startup & Reproducibility Findings

### 3.1. Dependency Manifests & Environment Gaps

1. **Missing Backend Dependencies in `requirements.txt` (P1):**
   * `backend/requirements.txt` specifies 17 packages, but omits:
     - `scikit-learn`: Required by `backend/ml/sales_models.py` and `sales_forecast.py`.
     - `python-multipart`: Required by FastAPI for handling `UploadFile` in `upload_document`.
     - `pytest`: Required to run the 134 automated tests.
   * *Impact:* A new developer running `pip install -r requirements.txt` cannot execute ML scripts, upload documents, or run tests with `pytest`.
2. **Missing `test` Script in `frontend/package.json` (P2):**
   * `frontend/package.json` defines `"dev"`, `"build"`, `"start"`, and `"lint"`, but has no `"test"` script.
   * The gateway integration suite `test_gateway.mjs` must be run manually via `node test_gateway.mjs`.
3. **Virtual Environment Isolation (P2):**
   * The repository's `backend/venv` contains Python 3.12 and `sqlglot`, but does not have `pytest` installed.
   * Running `pytest` via global Python 3.12 fails with `ModuleNotFoundError: No module named 'sqlglot'` unless `PYTHONPATH` includes `backend/venv/Lib/site-packages`.
4. **Outdated Startup Script (`start_app.bat`) (P0):**
   * Line 4 runs `venv\Scripts\python main.py`.
   * `backend/main.py:1028` binds to `host="0.0.0.0", port=8000, reload=True`.
   * This exposes FastAPI directly on all network interfaces with debug auto-reload enabled, breaking the requirement for private network isolation.
5. **Database Path & Spurious Root File (P2):**
   * An empty 0-byte file exists at `C:\DayScout\datascout.db`, while the active, populated SQLite database (864 KB) resides at `C:\DayScout\backend\datascout.db`.
   * `backend/init_db.py:6-14` resolves `candidate = os.path.join(base_dir, "datascout.db")`, but if launched from root with relative paths, ambiguity exists.
   * Both `*.db` and `backend/ml/artifacts/` are ignored by `.gitignore`. A fresh clone contains neither database tables nor model artifacts until setup commands are executed.

---

## 4. Security Findings

| Finding ID | Severity | File / Location | Description & Evidence | Remediation Plan |
| :--- | :---: | :--- | :--- | :--- |
| **SEC-01** | **P0** | System Architecture | **Absence of User Authentication Layer.** The application has no user authentication or login system. Direct public exposure exposes all analytics, database query execution, agent execution, and settings to unauthenticated visitors. | Place an authenticated ingress proxy (Nginx with HTTP Basic Auth / OAuth2-Proxy / Cloudflare Access) in front of Next.js. |
| **SEC-02** | **P0** | `backend/main.py:1028`, `start_app.bat:4` | **FastAPI Bound to `0.0.0.0` by Default.** Launching `main.py` binds uvicorn to `0.0.0.0:8000`, exposing the backend to all network interfaces. | Enforce `HOST=127.0.0.1` binding in production and remove `0.0.0.0` default in `main.py` and startup scripts. |
| **SEC-03** | **P1** | `backend/main.py:126-131` | **Startup Event Lifecycle Deprecation.** `@app.on_event("startup")` emits a FastAPI deprecation warning. Future FastAPI releases will drop this in favor of `lifespan` context managers. | Refactor startup database check to FastAPI `lifespan` event handler. |
| **SEC-04** | **P1** | `backend/main.py:330-345` | **In-Memory Background Tasks Vulnerability.** Document ingestion runs in FastAPI's in-process `BackgroundTasks`. Process restarts or container termination kill running jobs, leaving SQLite records dangling in `'processing'`. | Add a startup reconciliation pass that marks stale `'processing'` documents as `'failed'` upon server restart. |
| **SEC-05** | **P2** | `backend/DEPLOYMENT.md`, `backend/AZURE_DEPLOYMENT.md` | **Obsolete Legacy Deployment Docs.** Contain instructions to push to old `MBilalKhanAI` repositories and expose FastAPI directly to the internet on DigitalOcean / Azure. | Archive or replace obsolete deployment documentation with the unified private architecture specification. |

---

## 5. Database & Data Persistence Risks

### 5.1. SQLite Concurrency & Locking
* **Connection Mode:** `backend/main.py:80-85` and `backend/db_schema.py:15-27` connect to SQLite without setting `PRAGMA journal_mode = WAL;`.
* **Default Rollback Journal Mode:** In standard rollback mode, any write lock on SQLite blocks all readers. Concurrent analytical queries or background writes to `agent_logs` and `query_audit` can trigger `sqlite3.OperationalError: database is locked`.
* **Busy Timeout:** `sqlite3.connect()` uses default timeout (5.0s) without an explicit busy handler.
* **Remediation:** Configure `PRAGMA journal_mode = WAL;` and `PRAGMA busy_timeout = 5000;` during database connection initialization.

### 5.2. Ephemeral Storage Data Loss Risk
* Uploaded PDF reports are written to `backend/reports/<uuid>.pdf`.
* The SQLite database is written to `backend/datascout.db`.
* ML artifacts reside in `backend/ml/artifacts/`.
* **Risk:** Deploying on ephemeral cloud containers (e.g. serverless containers without volume mounts, default Heroku/Render) causes **complete data wipeout** upon container reboot or redeploy.
* **Remediation:** In containerized or VM deployment, strictly bind-mount persistent host directories or named Docker volumes for `datascout.db`, `reports/`, and `ml/artifacts/`.

### 5.3. Synthetic Data Loading
* `backend/init_db.py` creates table schemas idempotently (`CREATE TABLE IF NOT EXISTS`), but does **NOT** seed data.
* If the database file is newly created, all business tables contain 0 rows.
* Seeding requires running `python -m data.generate_business_data` explicitly.
* For automated container deployment, an entrypoint script should check if the database contains business records and seed them automatically if empty.

---

## 6. Verification Checks Executed & Empirical Results

All checks were executed directly on `C:\DayScout` during this audit. No historical results were assumed.

| Verification Vector | Command Executed | Working Directory | Result / Output | Status |
| :--- | :--- | :--- | :--- | :---: |
| **Backend Test Suite (Pytest)** | `$env:PYTHONPATH="C:\DayScout\backend;C:\DayScout\backend\venv\Lib\site-packages"; py -3.12 -m pytest` | `C:\DayScout\backend` | `134 passed, 3 warnings in 29.97s` | **PASS** |
| **Backend Test Suite (Unittest)** | `$env:PYTHONPATH="C:\DayScout\backend;C:\DayScout\backend\venv\Lib\site-packages"; py -3.12 -m unittest discover -s tests -p "test_*.py"` | `C:\DayScout\backend` | `Ran 134 tests in 10.705s, OK` | **PASS** |
| **Phase 7B Functional Suite** | `$env:PYTHONPATH="C:\DayScout\backend;C:\DayScout\backend\venv\Lib\site-packages"; py -3.12 -m unittest tests/test_phase7b_functional_integrity.py` | `C:\DayScout\backend` | `Ran 16 tests in 0.258s, OK` | **PASS** |
| **Gateway Integration Suite** | `node test_gateway.mjs` | `C:\DayScout\frontend` | `6/6 test groups passed (14 routes, byte meters, traversal guards)` | **PASS** |
| **Frontend TypeScript Check** | `npx tsc --noEmit` | `C:\DayScout\frontend` | `Exited 0 errors` | **PASS** |
| **Frontend ESLint Check** | `npm run lint` | `C:\DayScout\frontend` | `Exited 0 errors` | **PASS** |
| **Next.js Production Build** | `npm run build` | `C:\DayScout\frontend` | `Compiled in 9.2s (10 static routes, 2 dynamic routes)` | **PASS** |
| **Git Working Tree Hygiene** | `git diff --check` | `C:\DayScout` | `Clean (zero merge conflicts, whitespace valid)` | **PASS** |
| **Git Status** | `git status` | `C:\DayScout` | `Branch 'main' up to date with 'intelliops/main'` | **VERIFIED** |

---

## 7. Deployment Options Evaluation

### Option A: Private Single-Machine or VM Deployment with Authenticated Reverse Proxy
* **Architecture:** Linux VPS (e.g. Ubuntu 24.04 on AWS Lightsail / DigitalOcean Droplet / Hetzner) running Next.js (port 3000) and FastAPI (port 8000) managed via systemd/PM2, fronted by Nginx with HTTP Basic Authentication or Caddy.
* **Security:** High. Ingress proxy terminates TLS and enforces authentication on all routes. FastAPI binds strictly to `127.0.0.1:8000` (firewall blocks external port 8000).
* **Storage:** Native host filesystem. SQLite, PDF uploads, and ML artifacts persist across restarts with zero container volume overhead.
* **Complexity:** Low-Medium. Requires OS packages, systemd unit files, and Nginx reverse proxy configuration.
* **Cost:** $4–$6/month.

### Option B: Containerized Deployment via Docker Compose with Private Network & Ingress Auth (RECOMMENDED)
* **Architecture:** Multi-container `docker-compose.yml`:
  1. `ingress`: Lightweight Nginx or Caddy container enforcing HTTP Basic Auth and TLS, exposing ports 80/443.
  2. `frontend`: Next.js production container listening on internal port 3000.
  3. `backend`: FastAPI production container listening on internal port 8000.
  4. `storage_volume`: Named Docker volumes for SQLite database (`/app/backend/datascout.db`) and uploaded PDFs (`/app/backend/reports`).
* **Security:** Outstanding. FastAPI and Next.js are on an internal private Docker bridge network. FastAPI port 8000 is **not published** to the host. External ingress traffic hits only the authenticated reverse proxy.
* **Storage:** Clean persistence via Docker named volumes. Survives image rebuilds and container redeployments.
* **Complexity:** Low. A single command (`docker compose up -d`) starts the entire stack reproducibly on any VM or developer machine.
* **Cost:** $4–$6/month on any standard VPS, or $0 for local demonstration.
* **Interview / Demo Suitability:** Superb. Interviewers or evaluators can clone, configure `.env`, and launch the full platform in one command without manual Node/Python environment setup.

### Option C: Split Frontend / Backend Managed Hosting (e.g. Vercel + Render/Fly.io)
* **Architecture:** Next.js hosted on Vercel, FastAPI hosted on Render/Railway.
* **Security:** High Risk / Difficult. Vercel deployments are public by default; protecting Vercel routes requires Cloudflare Access or Edge Middleware authentication. FastAPI must expose a public URL, requiring strict IP whitelisting or mutual TLS to prevent public bypass.
* **Storage:** Unsuitable. Vercel has a read-only serverless filesystem. Uploaded documents fail without AWS S3 integration. Render/Railway ephemeral filesystems require migrating SQLite to managed PostgreSQL.
* **Complexity:** High. Requires managing two cloud platforms, S3 buckets, managed databases, and complex CORS.
* **Cost:** $15–$35+/month.

---

## 8. Recommended Deployment Architecture & Rationale

### 8.1. Primary Recommendation: Option B (Docker Compose with Authenticated Ingress)
Option B is the primary recommendation for IntelliOps AI. It fulfills every security, persistence, and portfolio requirement:
1. **Guaranteed Network Isolation:** FastAPI runs in a private Docker container without exposed host ports; only the internal Next.js gateway container can reach it.
2. **Mandatory Ingress Authentication:** An Nginx ingress service with HTTP Basic Auth (or forward auth) guards all inbound traffic (`/*`, `/api/*`, `/chat`).
3. **Data Persistence:** Named volumes mount `datascout.db`, `reports/`, and `ml/artifacts/`, ensuring data survives container lifecycle events.
4. **Zero Cloud Vendor Lock-in & Zero Cost Demonstration:** Runs equally well on a $5 cloud VPS, a private home server, or locally via Docker Desktop for portfolio demonstration.

### 8.2. Fallback Recommendation: Option A (Single VM with Nginx & systemd)
If Docker is unavailable in the target deployment environment, Option A provides identical security isolation using host loopback bindings (`127.0.0.1`) and systemd process supervisors.

---

## 9. Prioritized Phase 8B Implementation Plan

Phase 8B must be implemented in small, testable, non-breaking steps:

```
┌────────────────────────────────────────────────────────────────────────┐
│                        PHASE 8B ROADMAP                                │
├────────────────────────────────────────────────────────────────────────┤
│  STEP 1: Dependency Manifests & SQLite Hardening (P1)                  │
│          - Add scikit-learn, python-multipart, pytest to requirements  │
│          - Enable PRAGMA journal_mode = WAL & busy_timeout in SQLite   │
│          - Add "test" script to frontend package.json                  │
├────────────────────────────────────────────────────────────────────────┤
│  STEP 2: Startup Lifespan & Background Task Resilience (P1)            │
│          - Migrate @app.on_event("startup") to FastAPI lifespan        │
│          - Reconcile dangling 'processing' documents on startup        │
│          - Auto-seed synthetic data if database is fresh               │
├────────────────────────────────────────────────────────────────────────┤
│  STEP 3: Containerization & Ingress Auth Layer (P0 / P1)               │
│          - Create multi-stage frontend Dockerfile (standalone output)  │
│          - Create production backend Dockerfile (non-root user)        │
│          - Create Nginx authenticated reverse proxy configuration      │
│          - Create docker-compose.yml with private networking & volumes │
├────────────────────────────────────────────────────────────────────────┤
│  STEP 4: Startup Scripts, Health Endpoints & Documentation (P1 / P2)   │
│          - Update start_app.bat & add start_app.sh (bind 127.0.0.1)    │
│          - Archive obsolete legacy deployment guides                   │
│          - Update root README.md with accurate quickstart steps        │
├────────────────────────────────────────────────────────────────────────┤
│  STEP 5: End-to-End Release Smoke Verification (P1)                    │
│          - Run full test suites (backend 134, integrity 16, gateway 6) │
│          - Execute automated live smoke test through Ingress & Gateway │
│          - Verify zero-credential exposure and fail-closed security    │
└────────────────────────────────────────────────────────────────────────┘
```

---

## 10. Acceptance Criteria for Phase 8B Steps

### Step 1: Dependency Manifests & SQLite Hardening
* `backend/requirements.txt` contains `scikit-learn`, `python-multipart`, and `pytest`.
* Fresh virtual environment installation succeeds without missing module errors.
* `get_db_connection()` executes `PRAGMA journal_mode = WAL;` and `PRAGMA busy_timeout = 5000;`.
* `frontend/package.json` includes `"test": "node test_gateway.mjs"`.

### Step 2: Startup Lifespan & Background Task Resilience
* FastAPI uses `lifespan(app: FastAPI)` without `@app.on_event` deprecation warnings.
* Any document in `documents` table with `status = 'processing'` upon startup is cleanly updated to `status = 'failed'` with an informative note ("Interrupted by server restart").
* If `datascout.db` has 0 rows in `products` table upon startup, `generate_business_data` automatically seeds the database.

### Step 3: Containerization & Ingress Auth Layer
* `frontend/Dockerfile` builds an optimized, production-ready Next.js standalone container.
* `backend/Dockerfile` runs as an unprivileged user, installs pinned requirements, and binds to `0.0.0.0` *only within the container network*.
* `docker-compose.yml` defines `ingress`, `frontend`, `backend`, and persistent volumes.
* An unauthenticated request to the ingress port returns `401 Unauthorized`.
* Providing valid ingress credentials grants access to Next.js and backend features.

### Step 4: Startup Scripts & Documentation
* `start_app.bat` and `start_app.sh` bind uvicorn strictly to `127.0.0.1` and pass `APP_ENV=development`.
* `README.md` reflects accurate prerequisites, dependency installation, and Docker deployment commands.
* Obsolete `backend/DEPLOYMENT.md` and `AZURE_DEPLOYMENT.md` are archived or updated.

### Step 5: End-to-End Verification
* 100% of all existing test suites (134 backend tests, 16 integrity tests, 6 gateway tests) pass without regression.
* Smoke test verifies browser -> Ingress -> Next.js Gateway -> FastAPI -> SQLite -> Response loop.
* `git diff --check` remains clean.

---

## 11. Files Likely to Require Changes in Phase 8B

1. `backend/requirements.txt` (add missing dependencies)
2. `backend/main.py` (lifespan migration, SQLite WAL mode, background task startup reconciliation)
3. `backend/init_db.py` (WAL mode pragma)
4. `backend/db_schema.py` (WAL mode pragma in connection factory)
5. `frontend/package.json` (add `"test"` script)
6. `frontend/Dockerfile` (new: production container build)
7. `backend/Dockerfile` (update: hardened non-root container build)
8. `docker-compose.yml` (new: full-stack private orchestration with ingress)
9. `ingress/nginx.conf` (new: authenticated reverse proxy configuration)
10. `start_app.bat` (update: fix 127.0.0.1 binding and branding)
11. `start_app.sh` (new: Unix startup script)
12. `README.md` (update: accurate setup and deployment instructions)
13. `backend/DEPLOYMENT.md` / `backend/AZURE_DEPLOYMENT.md` (archive or deprecate)

---

## 12. Explicit Unverified Items

In adherence to strict audit rules, the following items **could not be verified** during Phase 8A:
1. **Live Cloud Ingress Performance:** No cloud virtual machines or cloud reverse proxies (e.g. AWS ALB, Cloudflare Access) were provisioned or tested, as Phase 8A is audit-only.
2. **Pinecone Cloud Index Ingestion:** Live vector upsert to Pinecone was not tested with active API keys; behavior was verified using graceful offline fallback handling.
3. **OpenAI GPT-4o Live Generation:** Live token streaming from OpenAI was not tested with live paid API keys; behavior was verified using AST-validated analytical benchmarks and unconfigured key fallback handling.
4. **Multi-User Concurrent Database Write Contention:** Concurrent SQLite write load under heavy multi-threaded stress was evaluated via code inspection, not under live benchmark load.
5. **Cross-Platform macOS/Linux Native Execution:** Startup scripts and Python paths were verified on Windows 11; native Linux execution was verified conceptually against POSIX standards.
