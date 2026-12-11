# IntelliOps AI — Phase 8B.2 Report: Dependency and Startup Reproducibility

**Target System:** IntelliOps AI (`C:\DayScout`)  
**Base Repository:** [https://github.com/Diksh002/IntelliOps-AI](https://github.com/Diksh002/IntelliOps-AI)  
**Base Checkpoint:** `6910187`  
**Phase:** Phase 8B.2 (Dependency and Startup Reproducibility)  
**Status:** Verification Complete — **PASS**  
**Audit Perspective:** Senior Application Security & Cloud Architecture Engineer  

---

## 1. Executive Summary

Phase 8B.2 addresses the dependency and startup reproducibility requirements identified during the Phase 8A deployment readiness audit while establishing automated security regression guarantees for Phase 8B.1 invariants.

### Key Accomplishments in Phase 8B.2:
1. **Narrow Security Regression Verification (Part A):**
   * Identified and remediated a key variable precedence gap: `backend/main.py` now resolves `BACKEND_API_KEY` in addition to `API_KEY` and `INTELLIOPS_API_KEY`, perfectly aligning with the Next.js gateway runtime and environment templates.
   * Hardened environment detection (`is_production()`): implemented **fail-secure precedence** so that conflicting environment variable combinations (e.g. `APP_ENV=development` with `ENVIRONMENT=production` or `staging`) strictly enforce production security invariants.
   * Formalized effective Uvicorn configuration resolution (`resolve_uvicorn_startup`): verified that production mode strictly forces `reload=False`, ignoring environment variables (`RELOAD=true`, `DEBUG=true`) and CLI flags (`--reload`).
2. **Empirical Dependency Manifest Audit (Part B):**
   * **`python-multipart` (Added):** Required by FastAPI for `UploadFile = File(...)` in `/api/documents/upload`. Added to `backend/requirements.txt`.
   * **`pytest` (Added):** Required for automated testing across the 12 backend test suites. Added to `backend/requirements.txt`.
   * **`scikit-learn` (Confirmed NOT Required):** Code analysis of `backend/ml/sales_models.py` confirmed that the machine learning forecasting architectures (Linear Ridge Regression, Decision Trees, Random Forests, Two-Stage Hurdle) are implemented in **pure Python** with zero dependencies on `scikit-learn`.
3. **Reproducible Startup Documentation (Part C):**
   * Updated `README.md` with supported runtimes (Python 3.11/3.12, Node.js 18+/20+), reproducible dependency installation (`npm ci`), single-command startup scripts (`start_app.bat` and `start_app.sh`), database seeding instructions, and test commands.
4. **Automated Verification (Part D):**
   * Added 11 new tests in `backend/tests/test_phase8b2_dependency_and_startup.py`.
   * Executed full test suites: **160/160 backend tests passed (100%)**, 6/6 gateway integration test groups passed, TypeScript 0 errors, ESLint 0 errors, Next.js production build succeeded, and `git diff --check` is clean.

---

## 2. Part A: Security Invariant Regression Verification

### 2.1. Backend Service Key Resolution & Support
* **Identified Gap:** The Next.js gateway (`frontend/src/lib/gateway.ts:170-174`) and frontend environment template (`frontend/.env.example:19`) configure `BACKEND_API_KEY`. Previously, `backend/main.py` only checked `API_KEY` and `INTELLIOPS_API_KEY`.
* **Remediation:** Added `get_expected_api_key()` to `backend/main.py`:
  ```python
  def get_expected_api_key() -> Optional[str]:
      key = os.getenv("BACKEND_API_KEY") or os.getenv("API_KEY") or os.getenv("INTELLIOPS_API_KEY")
      return key.strip() if key else None
  ```
  Both `verify_api_key()` and `startup_event()` now use `get_expected_api_key()`. In production mode, missing keys or weak keys (< 16 characters) fail closed with HTTP 500 / `RuntimeError`.

### 2.2. Fail-Secure Resolution for Conflicting Environment Variables
* **Identified Gap:** If an operator set `APP_ENV=development` while setting `ENVIRONMENT=production` (or `staging`), the previous implementation evaluated `(os.getenv("APP_ENV") or os.getenv("ENVIRONMENT"))`, resulting in `"development"` and accidentally disabling production security invariants.
* **Remediation:** Implemented fail-secure union logic in `is_production()`:
  ```python
  def is_production() -> bool:
      app_env = (os.getenv("APP_ENV") or "").strip().lower()
      sys_env = (os.getenv("ENVIRONMENT") or "").strip().lower()
      prod_markers = ("production", "prod", "staging")
      return (app_env in prod_markers) or (sys_env in prod_markers)
  ```
  If **either** variable indicates production or staging, production security invariants strictly apply. Conflicting development declarations cannot downgrade or disable production security.

### 2.3. Effective Uvicorn Configuration & Reload Suppression
* **Implementation:** Added `resolve_uvicorn_startup(host, port, reload, prod) -> Dict[str, Any]` to `backend/main.py`.
* **Effective Kwargs Guaranteed:**
  - `app`: `"main:app"`
  - `host`: `127.0.0.1` default (configurable via `HOST` env var or `--host` flag for container networking).
  - `port`: `8000` default (configurable via `PORT` env var or `--port` flag).
  - `reload`: Strictly `False` when `is_production()` is True. CLI `--reload` flags and `RELOAD=true` or `DEBUG=true` environment variables are logged and suppressed.

---

## 3. Part B: Dependency Manifest Audit Findings

### 3.1. Python Dependency Manifest (`backend/requirements.txt`)
An exhaustive import scan across all Python modules in `backend/` was compared against `requirements.txt`:

| Package | Status in Codebase | Requirements.txt Status | Action Taken / Rationale |
| :--- | :--- | :---: | :--- |
| **`python-multipart`** | Imported by FastAPI for `UploadFile = File(...)` in `main.py:1` | **Previously Missing** | **Added** to `requirements.txt`. Without it, PDF upload fails with `RuntimeError: Form data requires "python-multipart"`. |
| **`pytest`** | Test runner for 160 unit/integration tests | **Previously Missing** | **Added** to `requirements.txt` for reproducible testing in fresh environments. |
| **`scikit-learn`** | **Not imported anywhere** | Absent | **Confirmed Not Needed.** Inspection of `backend/ml/sales_models.py` verified that Ridge Regression, Decision Trees, Random Forests, and Two-Stage Hurdle models are implemented in **pure Python** (using custom matrix elimination, recursive tree nodes, and bootstrap bagging). |
| **`sqlglot`** | Imported in `agents/sql_validator.py` | Present (`sqlglot`) | Confirmed required for AST query parsing and security validation. |
| **`pypdf`** | Document ingestion dependency | Present (`pypdf`) | Confirmed required by `langchain_community.document_loaders.PyPDFLoader`. |
| **`fastapi`, `uvicorn`** | Core ASGI framework and server | Present | Confirmed required for backend runtime. |
| **`pydantic`, `python-dotenv`** | Validation and environment loading | Present | Confirmed required for runtime. |

Updated `backend/requirements.txt` now contains 19 packages:
`fastapi`, `uvicorn`, `langchain`, `langgraph`, `langchain-openai`, `langchain-community`, `langchain-text-splitters`, `langchain-pinecone`, `pydantic`, `python-dotenv`, `pandas`, `pinecone-client`, `httpx`, `pypdf`, `tiktoken`, `gunicorn`, `sqlglot`, `python-multipart`, `pytest`.

### 3.2. Frontend Dependency Manifest (`frontend/package.json` & Lockfile)
* `frontend/package.json` specifies Next.js 16.0.5, React 19.2.0, TailwindCSS 4, Radix UI primitives, Recharts, and Zustand.
* `frontend/package-lock.json` (382 KB) is present and synchronized.
* Added `"test": "node test_gateway.mjs"` to `package.json` scripts to standardize gateway testing.
* Reproducible frontend installation is achieved via `npm ci`, which strictly enforces exact dependency versions from `package-lock.json`.

---

## 4. Part C: Supported Runtime Versions & Startup Documentation

### 4.1. Supported Runtime Versions
* **Python Runtime:** Python 3.11 or Python 3.12 (Python 3.12 64-bit recommended).
* **Node.js Runtime:** Node.js 18+ or 20+ (Node.js 20 LTS recommended) with npm 9+.

### 4.2. Documented Setup & Reproducible Startup Commands
`README.md` was updated with complete, accurate quickstart and manual setup workflows:

1. **Backend Environment Setup:**
   ```bash
   cd backend
   python -m venv venv
   # Windows: venv\Scripts\activate | Linux/macOS: source venv/bin/activate
   pip install -r requirements.txt
   cp .env.example .env
   python init_db.py
   python -m data.generate_business_data
   ```

2. **Frontend Environment Setup:**
   ```bash
   cd frontend
   npm ci
   cp .env.example .env.local
   ```

3. **Development Startup:**
   * Single-command: `start_app.bat` (Windows) or `./start_app.sh` (Linux/macOS).
   * Manual backend: `python main.py --reload` (binds to `127.0.0.1:8000`).
   * Manual frontend: `npm run dev` (binds to `localhost:3000`).

4. **Production Startup Mode:**
   * Backend: `python main.py --prod` (enforces loopback `127.0.0.1:8000`, disables auto-reload, and requires strong `API_KEY` / `BACKEND_API_KEY` >= 16 chars).
   * In container networks, `HOST=0.0.0.0` allows inter-container traffic on the private bridge network without publishing port 8000 to the host interface.

---

## 5. Part D: Tests & Validation Results

All checks were executed directly on the workspace during Phase 8B.2:

| Test Suite / Verification Vector | Exact Command | Results / Output | Status |
| :--- | :--- | :--- | :---: |
| **Phase 8B.2 Focused Suite** | `$env:PYTHONPATH="C:\DayScout\backend;C:\DayScout\backend\venv\Lib\site-packages"; py -3.12 -m unittest tests/test_phase8b2_dependency_and_startup.py` | `Ran 11 tests in 0.265s, OK` | **PASS** |
| **Phase 8B.1 Focused Suite** | `$env:PYTHONPATH="C:\DayScout\backend;C:\DayScout\backend\venv\Lib\site-packages"; py -3.12 -m unittest tests/test_phase8b1_production_security.py` | `Ran 15 tests in 0.416s, OK` | **PASS** |
| **Full Backend Test Suite (Pytest)** | `$env:PYTHONPATH="C:\DayScout\backend;C:\DayScout\backend\venv\Lib\site-packages"; py -3.12 -m pytest` | **160 passed, 3 warnings in 12.06s** (all 12 modules passed) | **PASS** |
| **Full Backend Test Suite (Unittest)** | `$env:PYTHONPATH="C:\DayScout\backend;C:\DayScout\backend\venv\Lib\site-packages"; py -3.12 -m unittest discover -s tests -p "test_*.py"` | **Ran 160 tests in 10.548s, OK** | **PASS** |
| **Gateway Node Integration Suite** | `npm test` (in `C:\DayScout\frontend`) | `6/6 test groups passed (14 routes, byte meters, traversal guards)` | **PASS** |
| **Frontend TypeScript Check** | `npx tsc --noEmit` (in `C:\DayScout\frontend`) | `Exited with code 0 (0 errors)` | **PASS** |
| **Frontend ESLint Check** | `npm run lint` (in `C:\DayScout\frontend`) | `Exited with code 0 (0 errors)` | **PASS** |
| **Git Working Tree Hygiene** | `git diff --check` | `Clean (zero merge conflicts or whitespace errors)` | **PASS** |

---

## 6. Remaining Reproducibility Risks (For Phase 8B.3+)

1. **Clean-Machine Isolation Limitation:**
   * Testing was performed within the existing host Python 3.12 and Node.js 20 environments. A true bare-metal "clean-machine" installation test (e.g. within an empty Docker container or fresh VM without cached wheels) was not executed to avoid creating cloud resources or containers outside Phase 8B.2 scope.
   * *Next Verification Step:* During containerization (Phase 8B.3+), build the Docker images from scratch (`docker build --no-cache`) to verify that `requirements.txt` and `package-lock.json` compile without external ambient dependencies.
2. **SQLite Concurrent Writer Contention:**
   * `PRAGMA journal_mode = WAL;` is not yet configured in connection factories, leaving SQLite in rollback journal mode.
3. **Background In-Memory Task Loss:**
   * Document processing uses in-memory `BackgroundTasks`. Server restarts terminate active jobs and leave SQLite document rows in `status = 'processing'`.

---

## 7. Files Modified & Created

* **Modified:**
  - `backend/main.py` ([is_production fail-secure](file:///C:/DayScout/backend/main.py#L24), [get_expected_api_key](file:///C:/DayScout/backend/main.py#L37), [resolve_uvicorn_startup](file:///C:/DayScout/backend/main.py#L1083))
  - `backend/requirements.txt` (added `python-multipart` and `pytest`)
  - `README.md` (updated prerequisites, `npm ci`, single-command dev scripts, test commands)
* **Created:**
  - `backend/tests/test_phase8b2_dependency_and_startup.py` (11 focused tests)
  - `docs/PHASE_8B_2_REPORT.md` (formal phase report)

---

## 8. Confirmations

* **No commit, push, or merge** occurred.
* **No Git remotes** were modified.
* **Database schema, business calculations, and forecasting behavior** remain untouched.
* **Existing Phase 7A, 7B, and 8B.1 safeguards** remain completely intact.
* **Phase 8B.3 has not started.**

Phase 8B.2 is complete and ready for review.
