import assert from "node:assert/strict";
import http from "node:http";
import { validateRoute, forwardToBackend, readBoundedBody, MAX_JSON_SIZE, MAX_UPLOAD_SIZE } from "./src/lib/gateway.ts";
import { NextRequest } from "next/server.js";

async function runGatewayTests() {
  console.log("=== Running Next.js Server-Side Gateway Unit & Integration Tests ===");

  // 1. Path Allowlist & Method Validation
  console.log("Test 1: Permitted routes allow valid methods");
  assert.equal(validateRoute("stats", "GET").allowed, true);
  assert.equal(validateRoute("documents", "GET").allowed, true);
  assert.equal(validateRoute("documents/upload", "POST").allowed, true);
  assert.equal(validateRoute("agents/activity", "GET").allowed, true);
  assert.equal(validateRoute("agents/execute", "POST").allowed, true);
  assert.equal(validateRoute("agents/custom", "GET").allowed, true);
  assert.equal(validateRoute("agents/custom", "POST").allowed, true);
  assert.equal(validateRoute("agents/custom/42", "DELETE").allowed, true);
  assert.equal(validateRoute("analytics/summary", "GET").allowed, true);
  assert.equal(validateRoute("settings", "GET").allowed, true);
  assert.equal(validateRoute("settings", "POST").allowed, true);
  assert.equal(validateRoute("history", "GET").allowed, true);
  assert.equal(validateRoute("sql/query", "POST").allowed, true);
  assert.equal(validateRoute("ml/status", "GET").allowed, true);
  assert.equal(validateRoute("health", "GET").allowed, true);
  assert.equal(validateRoute("health/liveness", "GET").allowed, true);
  assert.equal(validateRoute("health/readiness", "GET").allowed, true);
  assert.equal(validateRoute("chat", "POST").allowed, true);
  console.log("  ✓ All 16 permitted routes validated successfully");

  // 2. Disallowed Routes & Methods
  console.log("Test 2: Disallowed routes and methods are rejected");
  const disallowedPath = validateRoute("unauthorized/admin/config", "GET");
  assert.equal(disallowedPath.allowed, false);
  assert.equal(disallowedPath.status, 403);

  const disallowedMethod = validateRoute("stats", "DELETE");
  assert.equal(disallowedMethod.allowed, false);
  assert.equal(disallowedMethod.status, 405);

  const disallowedChatMethod = validateRoute("chat", "GET");
  assert.equal(disallowedChatMethod.allowed, false);
  assert.equal(disallowedChatMethod.status, 405);
  console.log("  ✓ Disallowed paths (403) and methods (405) rejected");

  // 3. Path Traversal Rejection
  console.log("Test 3: Path traversal is strictly rejected");
  const traversal1 = validateRoute("../etc/passwd", "GET");
  assert.equal(traversal1.allowed, false);
  assert.equal(traversal1.status, 403);

  const traversal2 = validateRoute("stats/../../config", "GET");
  assert.equal(traversal2.allowed, false);
  assert.equal(traversal2.status, 403);

  const traversal3 = validateRoute("stats\\..\\config", "GET");
  assert.equal(traversal3.allowed, false);
  assert.equal(traversal3.status, 403);
  console.log("  ✓ Path traversal attempts rejected with 403");

  // 4. Request Size Limit Enforcement (Content-Length, Actual Stream Bytes & Bounded Reading)
  console.log("Test 4: Request size limits enforced based on Content-Length AND actual bytes");
  assert.equal(MAX_UPLOAD_SIZE, 10551296); // 10MB file + 64KB multipart overhead
  assert.equal(MAX_JSON_SIZE, 2097152);

  // 4a. Oversized declared Content-Length
  const oversizedDeclaredReq = new NextRequest("http://localhost:3000/api/sql/query", {
    method: "POST",
    headers: {
      "content-length": (MAX_JSON_SIZE + 1000).toString(),
      "content-type": "application/json"
    },
    body: JSON.stringify({ query: "SELECT 1" })
  });
  const declResponse = await forwardToBackend(oversizedDeclaredReq, "sql/query");
  assert.equal(declResponse.status, 413);
  const declData = await declResponse.json();
  assert.match(declData.error, /Payload too large/);
  console.log("  ✓ Oversized declared Content-Length rejected early (413)");

  // 4b. Stream byte meter stops consumption immediately when limit exceeded (without unbounded buffering)
  let pulledChunks = 0;
  const infiniteStream = new ReadableStream({
    pull(controller) {
      pulledChunks++;
      // Enqueue 512KB chunk
      controller.enqueue(new Uint8Array(512 * 1024));
    }
  });
  const streamResult = await readBoundedBody(infiniteStream, MAX_JSON_SIZE);
  assert.equal(streamResult.exceeded, true);
  assert.equal(streamResult.buffer, null);
  // Total pulls must not exceed 5 (5 * 512KB = 2.5MB > 2MB limit), proving immediate cancellation
  assert.ok(pulledChunks <= 5, `Expected <= 5 pulls before cancel, got ${pulledChunks}`);
  console.log(`  ✓ Infinite stream halted consumption at chunk ${pulledChunks} without unbounded buffering`);

  // 4c. Missing Content-Length with oversized actual body stream
  let chunksRead = 0;
  const oversizedBodyStream = new ReadableStream({
    pull(controller) {
      chunksRead++;
      if (chunksRead > 5) {
        controller.close();
        return;
      }
      controller.enqueue(new Uint8Array(600 * 1024)); // 5 * 600KB = 3.0MB > 2MB
    }
  });
  const missingClReq = new NextRequest("http://localhost:3000/api/sql/query", {
    method: "POST",
    headers: {
      "content-type": "application/json"
      // Note: No content-length header
    },
    body: oversizedBodyStream,
    // @ts-expect-error duplex required for stream body
    duplex: "half"
  });
  const missingClRes = await forwardToBackend(missingClReq, "sql/query");
  assert.equal(missingClRes.status, 413);
  const missingClData = await missingClRes.json();
  assert.match(missingClData.error, /request body exceeds/);
  console.log("  ✓ Missing Content-Length with oversized body rejected by byte meter (413)");

  // 4d. Spoofed Content-Length (declares 100 bytes, sends 3MB)
  let spoofChunks = 0;
  const spoofStream = new ReadableStream({
    pull(controller) {
      spoofChunks++;
      if (spoofChunks > 4) {
        controller.close();
        return;
      }
      controller.enqueue(new Uint8Array(800 * 1024)); // 4 * 800KB = 3.2MB
    }
  });
  const spoofReq = new NextRequest("http://localhost:3000/api/sql/query", {
    method: "POST",
    headers: {
      "content-length": "100", // Spoofed small header
      "content-type": "application/json"
    },
    body: spoofStream,
    // @ts-expect-error duplex required for stream body
    duplex: "half"
  });
  const spoofRes = await forwardToBackend(spoofReq, "sql/query");
  assert.equal(spoofRes.status, 413);
  console.log("  ✓ Spoofed small Content-Length detected and rejected by actual byte meter (413)");

  // 5. Upstream Service Unavailable (Safe Error Handling - HTTP 502)
  console.log("Test 5: Safe error handling on unreachable upstream (502 Bad Gateway)");
  process.env.INTERNAL_BACKEND_URL = "http://127.0.0.1:59999"; // Non-existent port
  const unreachableReq = new NextRequest("http://localhost:3000/api/stats", {
    method: "GET"
  });
  const errResponse = await forwardToBackend(unreachableReq, "stats");
  assert.equal(errResponse.status, 502);
  const errData = await errResponse.json();
  assert.equal(errData.error, "Bad gateway: failed to connect to internal backend service.");
  assert.equal(JSON.stringify(errData).includes("59999"), false);
  console.log("  ✓ Unreachable upstream returns safe 502 without infrastructure leakage");

  // 6. Upstream Proxying with Header Sanitization & Server Credential Injection
  console.log("Test 6: Upstream proxying strips client X-API-Key and injects server BACKEND_API_KEY");
  let receivedHeaders = null;
  let receivedPath = null;
  const mockServer = http.createServer((req, res) => {
    receivedHeaders = req.headers;
    receivedPath = req.url;
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ status: "ok", received: true }));
  });

  await new Promise((resolve) => mockServer.listen(0, "127.0.0.1", resolve));
  const serverPort = mockServer.address().port;
  process.env.INTERNAL_BACKEND_URL = `http://127.0.0.1:${serverPort}`;
  process.env.BACKEND_API_KEY = "super-secret-trusted-server-key-42";

  try {
    const clientReq = new NextRequest("http://localhost:3000/api/stats", {
      method: "GET",
      headers: {
        "x-api-key": "attacker-injected-bogus-key",
        "x-forwarded-for": "198.51.100.42",
        "accept": "application/json",
        "cookie": "session=secret-session-cookie",
        "authorization": "Bearer untrusted"
      }
    });

    const forwardRes = await forwardToBackend(clientReq, "stats");
    assert.equal(forwardRes.status, 200);
    const forwardData = await forwardRes.json();
    assert.equal(forwardData.status, "ok");

    // Verify upstream received the trusted server key, NOT the client key
    assert.equal(receivedHeaders["x-api-key"], "super-secret-trusted-server-key-42");
    assert.notEqual(receivedHeaders["x-api-key"], "attacker-injected-bogus-key");
    // Verify client IP was extracted and forwarded
    assert.equal(receivedHeaders["x-forwarded-for"], "198.51.100.42");
    assert.equal(receivedHeaders["x-real-ip"], "198.51.100.42");
    // Verify client cookies and arbitrary auth were NOT forwarded
    assert.equal(receivedHeaders["cookie"], undefined);
    assert.equal(receivedHeaders["authorization"], undefined);
    // Verify path correctly mapped to /api/stats
    assert.equal(receivedPath, "/api/stats");
    console.log("  ✓ Client X-API-Key stripped, server key injected, sensitive client headers omitted");

    // Test chat root path mapping
    const chatReq = new NextRequest("http://localhost:3000/chat", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ message: "Hello" })
    });
    const chatRes = await forwardToBackend(chatReq, "chat");
    assert.equal(chatRes.status, 200);
    assert.equal(receivedPath, "/chat");
    console.log("  ✓ Chat route mapped accurately to /chat root on backend");

    // Test 7: Request Correlation (X-Request-ID propagation & generation)
    console.log("Test 7: Request correlation (X-Request-ID propagation & generation)");
    const customReqId = "req-custom-trace-id-123456";
    const correlatedReq = new NextRequest("http://localhost:3000/api/stats", {
      method: "GET",
      headers: {
        "x-request-id": customReqId,
      }
    });
    const corrRes = await forwardToBackend(correlatedReq, "stats");
    assert.equal(corrRes.status, 200);
    assert.equal(receivedHeaders["x-request-id"], customReqId);
    assert.equal(corrRes.headers.get("x-request-id"), customReqId);
    console.log("  ✓ Valid client X-Request-ID forwarded to backend and returned in client response");

    // Auto-generate UUID when missing
    const missingReqIdReq = new NextRequest("http://localhost:3000/api/stats", {
      method: "GET"
    });
    const generatedRes = await forwardToBackend(missingReqIdReq, "stats");
    assert.equal(generatedRes.status, 200);
    const forwardedId = receivedHeaders["x-request-id"];
    assert.ok(forwardedId && forwardedId.length >= 16);
    assert.equal(generatedRes.headers.get("x-request-id"), forwardedId);
    console.log(`  ✓ Missing X-Request-ID auto-generated (${forwardedId}) and correlated across hop`);
  } finally {
    mockServer.close();
  }

  console.log("\n=== ALL GATEWAY UNIT & INTEGRATION TESTS PASSED ===");
}

runGatewayTests().catch((err) => {
  console.error("GATEWAY TEST FAILED:", err);
  process.exit(1);
});
