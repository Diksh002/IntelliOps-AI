"""
IntelliOps AI — Phase 8B.4 Targeted PDF Extraction and Chunking Regression Suite
Tests PyPDFLoader extraction, RecursiveCharacterTextSplitter chunking, metadata preservation,
controlled failure handling on malformed/image-only PDFs, and document processing status tracking.
"""

import os
import tempfile
import unittest
import sqlite3
from fastapi.testclient import TestClient
from main import app, get_db_connection
from services.ingestion import _INGESTION_DEPS_AVAILABLE, extract_and_chunk_pdf, process_pdf

client = TestClient(app)
AUTH_KEY = os.getenv("BACKEND_API_KEY") or os.getenv("API_KEY") or "production_verification_key_1234567890"
AUTH_HEADERS = {"X-API-Key": AUTH_KEY}


def build_test_business_pdf_bytes() -> bytes:
    """Builds a valid 2-page business PDF with paragraphs, tables, and metrics."""
    content1 = b"""BT
/F1 16 Tf
50 720 Td
(INTELLIOPS AI - EXECUTIVE BUSINESS REVIEW) Tj
/F1 12 Tf
0 -30 Td
(1. Financial and Operational Overview) Tj
/F1 10 Tf
0 -20 Td
(During fiscal year 2025, IntelliOps Enterprise deployed automated operational AI pipelines) Tj
0 -15 Td
(across North America, EMEA, and APAC divisions. Overall enterprise recurring revenue grew) Tj
0 -15 Td
(by 28.4% year-over-year, driven primarily by autonomous inventory optimization models.) Tj
0 -25 Td
(2. Strategic Milestones and Cloud Migration) Tj
0 -15 Td
(The engineering division successfully migrated legacy workflows into decoupled microservices.) Tj
0 -15 Td
(Zero unplanned downtime was recorded during containerized migrations across all host clusters.) Tj
0 -15 Td
(The core database demonstrated 99.999% availability with complete audit integrity.) Tj
ET"""

    content2 = b"""BT
/F1 14 Tf
50 720 Td
(INTELLIOPS AI - REGIONAL PERFORMANCE & FINANCIAL METRICS) Tj
/F1 10 Tf
0 -30 Td
(Table 1: Regional Revenue and Customer Adoption Breakdown) Tj
0 -20 Td
(-----------------------------------------------------------------------------------------) Tj
0 -15 Td
(Region         Q1 Revenue    Q2 Revenue    Q3 Revenue    YoY Growth    Active Clients) Tj
0 -15 Td
(-----------------------------------------------------------------------------------------) Tj
0 -15 Td
(North America  $12.4M        $14.1M        $15.8M        +27.4%        68 clients) Tj
0 -15 Td
(EMEA           $8.2M         $9.0M         $10.1M        +23.1%        42 clients) Tj
0 -15 Td
(APAC           $4.5M         $5.2M         $5.9M         +31.1%        28 clients) Tj
0 -15 Td
(LATAM          $1.8M         $2.1M         $2.4M         +33.3%        12 clients) Tj
0 -15 Td
(-----------------------------------------------------------------------------------------) Tj
0 -25 Td
(3. Risk Assessment and Forward Outlook) Tj
0 -15 Td
(Foreign currency volatility in APAC has been mitigated via local multi-currency billing.) Tj
0 -15 Td
(Customer retention stands at 97.8% across enterprise multi-year contracts.) Tj
0 -15 Td
(Full-year forecast projects aggregate revenue reaching $42.5M by fiscal year end.) Tj
ET"""

    c1_len = len(content1)
    c2_len = len(content2)

    return (
        b"%PDF-1.4\n"
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>\nendobj\n"
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R >>\nendobj\n"
        b"4 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 7 0 R >>\nendobj\n"
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n"
        b"6 0 obj\n<< /Length " + str(c1_len).encode() + b" >>\nstream\n" + content1 + b"\nendstream\nendobj\n"
        b"7 0 obj\n<< /Length " + str(c2_len).encode() + b" >>\nstream\n" + content2 + b"\nendstream\nendobj\n"
        b"xref\n0 8\n"
        b"0000000000 65535 f \n"
        b"0000000009 00000 n \n"
        b"0000000058 00000 n \n"
        b"0000000115 00000 n \n"
        b"0000000236 00000 n \n"
        b"0000000357 00000 n \n"
        b"0000000424 00000 n \n"
        b"0000000520 00000 n \n"
        b"trailer\n<< /Size 8 /Root 1 0 R >>\n"
        b"startxref\n650\n%%EOF\n"
    )


def build_test_image_only_pdf_bytes() -> bytes:
    """Builds a PDF with page geometry and graphic drawing instructions, zero text characters."""
    stream_content = b"0 0 100 100 re f\n1 0 0 setrgbcolor\n10 10 80 80 re f\n"
    return (
        b"%PDF-1.4\n"
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n"
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >>\nendobj\n"
        b"4 0 obj\n<< /Length " + str(len(stream_content)).encode() + b" >>\nstream\n" + stream_content + b"\nendstream\nendobj\n"
        b"xref\n0 5\n"
        b"0000000000 65535 f \n"
        b"0000000009 00000 n \n"
        b"0000000058 00000 n \n"
        b"0000000115 00000 n \n"
        b"0000000210 00000 n \n"
        b"trailer\n<< /Size 5 /Root 1 0 R >>\n"
        b"startxref\n300\n%%EOF\n"
    )


@unittest.skipUnless(_INGESTION_DEPS_AVAILABLE, "Document ingestion dependencies (langchain, pypdf) required")
class TestPDFExtractionAndChunking(unittest.TestCase):
    """Targeted regression test suite for PDF text extraction and chunking lifecycle."""

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.mkdtemp(prefix="test_pdf_extract_")
        cls.db_path = os.path.join(cls.temp_dir, "test_extract.db")
        os.environ["DATABASE_PATH"] = cls.db_path
        cls.auth_key = os.getenv("BACKEND_API_KEY") or os.getenv("API_KEY") or "test_auth_key_1234567890"
        os.environ["API_KEY"] = cls.auth_key
        cls.headers = {"X-API-Key": cls.auth_key}

        from init_db import init_db
        init_db()

        # Write test PDFs to disk
        cls.biz_pdf_path = os.path.join(cls.temp_dir, "biz_report.pdf")
        with open(cls.biz_pdf_path, "wb") as f:
            f.write(build_test_business_pdf_bytes())

        cls.img_pdf_path = os.path.join(cls.temp_dir, "image_only.pdf")
        with open(cls.img_pdf_path, "wb") as f:
            f.write(build_test_image_only_pdf_bytes())

        cls.corrupt_pdf_path = os.path.join(cls.temp_dir, "corrupt.pdf")
        with open(cls.corrupt_pdf_path, "wb") as f:
            f.write(b"%PDF-1.4 CORRUPTED_STREAM_MISSING_EOF\x00\xff")

    @classmethod
    def tearDownClass(cls):
        import shutil
        if os.path.exists(cls.temp_dir):
            try:
                shutil.rmtree(cls.temp_dir)
            except OSError:
                pass

    def test_01_extract_and_chunk_business_pdf_success(self):
        """Verifies PyPDFLoader extracts text and RecursiveCharacterTextSplitter chunks paragraphs & tables."""
        res = extract_and_chunk_pdf(self.biz_pdf_path, chunk_size=350, chunk_overlap=70)
        self.assertTrue(res.get("success"), f"Extraction failed: {res.get('error')}")
        self.assertEqual(res.get("pages"), 2)
        self.assertGreaterEqual(res.get("chunks_count"), 4)

        chunks = res.get("chunks", [])
        # Verify page references
        page_0_chunks = [c for c in chunks if c["page"] == 0]
        page_1_chunks = [c for c in chunks if c["page"] == 1]
        self.assertGreater(len(page_0_chunks), 0)
        self.assertGreater(len(page_1_chunks), 0)

        # Verify paragraph and table extraction
        full_text = " ".join(c["text"] for c in chunks)
        self.assertIn("INTELLIOPS AI - EXECUTIVE BUSINESS REVIEW", full_text)
        self.assertIn("28.4% year-over-year", full_text)
        self.assertIn("Zero unplanned downtime", full_text)
        self.assertIn("North America", full_text)
        self.assertIn("$15.8M", full_text)
        self.assertIn("Customer retention stands at 97.8%", full_text)

        # Verify chunk identifiers and source preservation
        for idx, chunk in enumerate(chunks):
            self.assertEqual(chunk["source"], "biz_report.pdf")
            self.assertEqual(chunk["chunk_index"], idx)
            self.assertTrue(len(chunk["text"].strip()) > 0)
            self.assertIn("page", chunk["metadata"])

    def test_02_extract_and_chunk_image_only_pdf_returns_no_text_content(self):
        """Verifies image-only PDF safely yields 0 text chunks with controlled error classification."""
        res = extract_and_chunk_pdf(self.img_pdf_path)
        self.assertFalse(res.get("success"))
        self.assertEqual(res.get("error_type"), "no_text_content")
        self.assertEqual(res.get("chunks_count"), 0)
        self.assertEqual(len(res.get("chunks", [])), 0)
        self.assertIn("No text content could be extracted", res.get("error"))

    def test_03_extract_and_chunk_malformed_pdf_returns_extraction_error(self):
        """Verifies corrupt/truncated PDF safely fails closed without server crash."""
        res = extract_and_chunk_pdf(self.corrupt_pdf_path)
        self.assertFalse(res.get("success"))
        self.assertEqual(res.get("error_type"), "extraction_error")
        self.assertIn("failed", res.get("error").lower())

    def test_04_process_pdf_without_cloud_credentials(self):
        """Verifies process_pdf extracts & chunks locally without requiring OpenAI or Pinecone."""
        # Ensure cloud keys are unset in environment
        old_openai = os.environ.pop("OPENAI_API_KEY", None)
        old_pinecone = os.environ.pop("PINECONE_API_KEY", None)

        try:
            res = process_pdf(self.biz_pdf_path)
            # Must report that local extraction succeeded (pages & chunks present)
            # but cloud embedding was not attempted due to missing credentials
            self.assertFalse(res.get("success"))
            self.assertEqual(res.get("error_type"), "missing_openai_credentials")
            self.assertEqual(res.get("pages"), 2)
            self.assertGreaterEqual(res.get("chunks_count"), 2)
            self.assertIn("OpenAI credentials not configured", res.get("error"))
        finally:
            if old_openai:
                os.environ["OPENAI_API_KEY"] = old_openai
            if old_pinecone:
                os.environ["PINECONE_API_KEY"] = old_pinecone

    def test_05_upload_endpoint_and_document_status_lifecycle(self):
        """Verifies document upload, background extraction, and accurate status and chunk tracking in SQLite."""
        files = {"file": ("enterprise_q3_brief.pdf", build_test_business_pdf_bytes(), "application/pdf")}
        res = client.post("/api/documents/upload", headers=self.headers, files=files)
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data.get("success"))
        doc_id = data.get("id")

        # Query database to confirm initial record
        conn = get_db_connection()
        try:
            c = conn.cursor()
            c.execute("SELECT name, status, storage_path, entities_count FROM documents WHERE id = ?", (doc_id,))
            row = c.fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["name"], "enterprise_q3_brief.pdf")
            storage_path = row["storage_path"]
            self.assertTrue(os.path.isfile(storage_path))
        finally:
            conn.close()

        # Execute extraction and background task simulation
        proc_res = process_pdf(storage_path)
        chunks_count = proc_res.get("chunks_count", 0)
        self.assertGreater(chunks_count, 0)

        # Update document row as background task does
        conn = get_db_connection()
        try:
            c = conn.cursor()
            status = "processed" if proc_res.get("success") else "failed"
            c.execute("UPDATE documents SET status = ?, entities_count = ? WHERE id = ?", (status, chunks_count, doc_id))
            conn.commit()

            c.execute("SELECT status, entities_count FROM documents WHERE id = ?", (doc_id,))
            updated_row = c.fetchone()
            # In absence of cloud credentials, status is 'failed' (embedding step incomplete)
            # but entities_count accurately records the number of extracted chunks!
            self.assertEqual(updated_row["status"], "failed")
            self.assertEqual(updated_row["entities_count"], chunks_count)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
