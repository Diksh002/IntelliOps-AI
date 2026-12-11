"""
IntelliOps AI — Phase 8B.3 Container Architecture & Deployment Invariant Verification Suite
Verifies Dockerfile security configurations, multi-stage frontend builds, non-root user execution,
.dockerignore hygiene, persistent volume wiring, compose network isolation, and fail-closed key enforcement.
"""

import os
import unittest
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None


class TestPhase8B3ContainerArchitecture(unittest.TestCase):
    """Automated unit and structural regression tests for Phase 8B.3 deployment architecture."""

    @classmethod
    def setUpClass(cls):
        cls.root_dir = Path(__file__).resolve().parent.parent.parent
        cls.backend_dir = cls.root_dir / "backend"
        cls.frontend_dir = cls.root_dir / "frontend"

    # --------------------------------------------------------------------------
    # 1. BACKEND DOCKERFILE VERIFICATION
    # --------------------------------------------------------------------------
    def test_backend_dockerfile_runtime_and_security(self):
        """Verify backend Dockerfile uses Python 3.12, non-root user, healthcheck, and data directory."""
        dockerfile_path = self.backend_dir / "Dockerfile"
        self.assertTrue(dockerfile_path.is_file(), "backend/Dockerfile must exist")
        content = dockerfile_path.read_text(encoding="utf-8")

        # 1. Python 3.12 runtime
        self.assertIn("python:3.12-slim", content, "Backend image must use Python 3.12-slim base")

        # 2. Dedicated non-root user
        self.assertIn("useradd", content, "Backend Dockerfile must create a non-root system user")
        self.assertIn("USER appuser", content, "Backend Dockerfile must execute as non-root appuser")

        # 3. Persistent data path configuration
        self.assertIn("DATABASE_PATH=/app/data/datascout.db", content, "Database path must default to /app/data")
        self.assertIn("REPORTS_DIR=/app/data/reports", content, "Reports path must default to /app/data/reports")
        self.assertIn("mkdir -p /app/data", content, "Dockerfile must provision /app/data directory")

        # 4. Layer caching: requirements.txt copied before application code
        req_copy_idx = content.find("COPY requirements.txt")
        app_copy_idx = content.find("COPY . .")
        self.assertNotEqual(req_copy_idx, -1, "Dockerfile must copy requirements.txt")
        self.assertNotEqual(app_copy_idx, -1, "Dockerfile must copy application code")
        self.assertLess(req_copy_idx, app_copy_idx, "requirements.txt must be copied and installed before application code")

        # 5. Healthcheck defined
        self.assertIn("HEALTHCHECK", content, "Backend Dockerfile must define a container HEALTHCHECK")
        self.assertIn("/api/health", content, "Healthcheck must probe /api/health endpoint")

        # 6. Entrypoint and execution
        self.assertIn("ENTRYPOINT [\"/app/docker-entrypoint.sh\"]", content, "Entrypoint must invoke docker-entrypoint.sh")

    # --------------------------------------------------------------------------
    # 2. FRONTEND DOCKERFILE VERIFICATION
    # --------------------------------------------------------------------------
    def test_frontend_dockerfile_multistage_and_nonroot(self):
        """Verify frontend Dockerfile implements multi-stage build, non-root user, and standalone runner."""
        dockerfile_path = self.frontend_dir / "Dockerfile"
        self.assertTrue(dockerfile_path.is_file(), "frontend/Dockerfile must exist")
        content = dockerfile_path.read_text(encoding="utf-8")

        # 1. Multi-stage build stages
        self.assertIn("FROM node:20-alpine AS deps", content, "Must define deps stage")
        self.assertIn("FROM node:20-alpine AS builder", content, "Must define builder stage")
        self.assertIn("FROM node:20-alpine AS runner", content, "Must define runner stage")

        # 2. Non-root user in runner
        self.assertIn("adduser --system --uid 1001 nextjs", content, "Must provision nextjs non-root user")
        self.assertIn("USER nextjs", content, "Frontend runner must switch to nextjs user")

        # 3. Reproducible lockfile installation
        self.assertIn("npm ci", content, "Frontend build must use npm ci for lockfile reproducibility")

        # 4. Built production assets
        self.assertIn("COPY --from=builder --chown=nextjs:nodejs /app/.next ./.next", content,
                      "Must copy .next build output from builder stage")

        # 5. Native fetch health check
        self.assertIn("HEALTHCHECK", content, "Frontend Dockerfile must define a HEALTHCHECK")
        self.assertIn("fetch('http://127.0.0.1:3000/')", content, "Frontend healthcheck must probe root endpoint")

    # --------------------------------------------------------------------------
    # 3. DOCKERIGNORE HYGIENE
    # --------------------------------------------------------------------------
    def test_dockerignore_rules_exclude_secrets_and_caches(self):
        """Verify .dockerignore files exclude secrets, virtualenvs, local databases, and node_modules."""
        for path in [self.root_dir / ".dockerignore", self.backend_dir / ".dockerignore", self.frontend_dir / ".dockerignore"]:
            self.assertTrue(path.is_file(), f"{path.name} must exist")
            content = path.read_text(encoding="utf-8")

            # Secrets exclusion
            self.assertIn(".env", content, f"{path.name} must ignore .env files")
            self.assertIn(".git", content, f"{path.name} must ignore .git directory")

            if "backend" in str(path):
                self.assertIn("venv", content, "Backend .dockerignore must ignore virtualenvs")
                self.assertIn("*.db", content, "Backend .dockerignore must ignore local databases")
                self.assertIn("reports/", content, "Backend .dockerignore must ignore uploaded reports")
                self.assertIn("__pycache__", content, "Backend .dockerignore must ignore pycache")

            if "frontend" in str(path):
                self.assertIn("node_modules/", content, "Frontend .dockerignore must ignore local node_modules")
                self.assertIn(".next/", content, "Frontend .dockerignore must ignore local .next build output")

    # --------------------------------------------------------------------------
    # 4. DOCKER-COMPOSE SECURITY & TOPOLOGY
    # --------------------------------------------------------------------------
    def test_docker_compose_network_isolation_and_ports(self):
        """Verify compose file isolates backend port, sets internal network, and mounts persistent volume."""
        compose_path = self.root_dir / "docker-compose.yml"
        self.assertTrue(compose_path.is_file(), "docker-compose.yml must exist")
        content = compose_path.read_text(encoding="utf-8")

        if yaml is not None:
            compose = yaml.safe_load(content)

            services = compose.get("services", {})
            self.assertIn("backend", services, "Compose must define backend service")
            self.assertIn("frontend", services, "Compose must define frontend service")

            backend = services["backend"]
            frontend = services["frontend"]

            # 1. Backend Port MUST NOT be published to the host
            self.assertNotIn("ports", backend, "Backend service MUST NOT publish ports to host machine")
            self.assertIn("8000", backend.get("expose", []), "Backend must expose 8000 internally only")

            # 2. Frontend must bind only to loopback interface (127.0.0.1:3000:3000)
            ports = frontend.get("ports", [])
            self.assertEqual(len(ports), 1, "Frontend should define exactly one port mapping")
            self.assertEqual(ports[0], "127.0.0.1:3000:3000",
                             "Frontend port must bind to loopback 127.0.0.1:3000:3000 to prevent direct public exposure")

            # 3. Network isolation: both services on internal bridge network
            self.assertIn("internal-net", backend.get("networks", []))
            self.assertIn("internal-net", frontend.get("networks", []))

            # 4. Persistent volume for backend
            volumes = backend.get("volumes", [])
            self.assertTrue(any("backend_data:/app/data" in v for v in volumes),
                            "Backend must mount backend_data volume at /app/data")

            # 5. Dependency health order: frontend depends on backend healthy
            depends_on = frontend.get("depends_on", {})
            self.assertIn("backend", depends_on)
            self.assertEqual(depends_on["backend"].get("condition"), "service_healthy")
        else:
            self.assertIn("services:", content)
            self.assertIn("backend:", content)
            self.assertIn("frontend:", content)
            self.assertIn("127.0.0.1:3000:3000", content)
            self.assertIn("backend_data:/app/data", content)
            self.assertIn("internal-net", content)
            self.assertIn("condition: service_healthy", content)
            backend_chunk = content.split("backend:")[1].split("frontend:")[0]
            self.assertNotIn("\n    ports:", backend_chunk)

    # --------------------------------------------------------------------------
    # 5. ENTRYPOINT DATA PRESERVATION & IDEMPOTENCY
    # --------------------------------------------------------------------------
    def test_docker_entrypoint_script_idempotency_logic(self):
        """Verify entrypoint script runs health check, recovers uninitialized databases, preserves records, and fails closed."""
        entrypoint_path = self.backend_dir / "docker-entrypoint.sh"
        self.assertTrue(entrypoint_path.is_file(), "backend/docker-entrypoint.sh must exist")
        content = entrypoint_path.read_text(encoding="utf-8")

        # 1. Audits database status via health checker
        self.assertIn("data.check_database_health", content, "Entrypoint must audit database via check_database_health")

        # 2. Preserves existing data when health check passes
        self.assertIn("Preserving persistent records", content, "Entrypoint must explicitly preserve persistent records")

        # 3. Only initializes schema and seeds data when uninitialized (code 2)
        self.assertIn("python init_db.py", content, "Entrypoint must initialize schema when uninitialized")
        self.assertIn("generate_business_data", content, "Entrypoint must seed demo data when uninitialized")

        # 4. Fails closed on corruption
        self.assertIn("exit 1", content, "Entrypoint must exit 1 on corruption")

    # --------------------------------------------------------------------------
    # 6. INGRESS PROXY & SECURITY SPECIFICATION
    # --------------------------------------------------------------------------
    def test_ingress_reverse_proxy_configuration_security(self):
        """Verify ingress reverse proxy configuration enforces user auth and resets direct frontend ports."""
        nginx_conf = self.root_dir / "deploy" / "ingress" / "nginx.conf.example"
        ingress_compose = self.root_dir / "deploy" / "ingress" / "docker-compose.ingress.example.yml"

        self.assertTrue(nginx_conf.is_file(), "nginx.conf.example must exist in deploy/ingress")
        self.assertTrue(ingress_compose.is_file(), "docker-compose.ingress.example.yml must exist in deploy/ingress")

        conf_content = nginx_conf.read_text(encoding="utf-8")
        compose_content = ingress_compose.read_text(encoding="utf-8")

        # 1. Mandatory user authentication boundary
        self.assertIn("auth_basic", conf_content, "Nginx config must define auth_basic boundary")
        self.assertIn("auth_basic_user_file", conf_content, "Nginx config must reference credentials file")
        self.assertNotIn("password123", conf_content, "Must not contain hard-coded credentials")
        self.assertNotIn("admin:admin", conf_content, "Must not contain hard-coded credentials")

        # 2. Upstream forwarding to frontend
        self.assertIn("server frontend:3000", conf_content, "Must proxy to frontend:3000 upstream")
        self.assertIn("proxy_pass http://intelliops_frontend", conf_content, "Must pass traffic to intelliops_frontend upstream")

        # 3. Direct frontend port reset in ingress compose
        self.assertIn("ports: !reset []", compose_content, "Ingress compose must reset frontend direct port publishing")
        self.assertIn("80:80", compose_content, "Ingress proxy must map port 80")
        self.assertIn("443:443", compose_content, "Ingress proxy must map port 443")

        # 4. OAuth2-Proxy SSO template directives & loop prevention
        self.assertIn("auth_request off;", conf_content, "OAuth2 proxy and auth locations must disable auth_request to prevent loops")
        self.assertIn("X-Original-URI", conf_content, "OAuth2 auth endpoint must pass original request URI")
        self.assertIn("upstream_http_x_auth_request_user", conf_content, "OAuth2 proxy template must capture user identity")

        # 5. TLS and trusted proxy documentation
        self.assertIn("TLS Termination", conf_content, "Must document TLS certificate requirements")
        self.assertIn("Trusted Ingress Proxy", conf_content, "Must document trusted proxy / real_ip assumptions")


if __name__ == "__main__":
    unittest.main()
