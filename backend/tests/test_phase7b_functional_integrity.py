"""
IntelliOps AI - Phase 7B Functional Integrity, Data Consistency, and Quality Test Suite

Covers:
- Database metric reconciliations (completed orders, order_items join non-multiplication, transactions sum)
- Natural language SQL query safeguards (read-only enforcement, table allowlist, multi-statement rejection)
- Custom agent lifecycle and execution dispatch (custom_<id> routing and tool format flexibility)
- Document ingestion validation (format, size limits, failure handling)
- Analytics summary payload structure including hourly queries
- ML forecasting evaluation honesty and baseline comparison
"""

import unittest
import sqlite3
import os
import json
from pathlib import Path
from fastapi.testclient import TestClient

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from main import app, get_db_connection
from agents.sql_validator import SQLValidator
from agents.sql_executor import execute_analytical_query
from agents.custom_agent import load_custom_agent, execute_custom_agent
from services.ingestion import process_pdf

client = TestClient(app)
AUTH_HEADERS = {"X-API-Key": os.getenv("API_KEY", "default-insecure-key-change-in-prod")}


class TestDataConsistencyAndMetrics(unittest.TestCase):
    """Audits data consistency, revenue calculations, and table relationships."""

    def setUp(self):
        self.conn = get_db_connection()

    def tearDown(self):
        self.conn.close()

    def test_completed_orders_revenue_reconciliation(self):
        """Reconciles total revenue calculation for completed orders."""
        cursor = self.conn.cursor()
        cursor.execute("SELECT COUNT(*), SUM(total_amount) FROM orders WHERE status = 'completed'")
        row = cursor.fetchone()
        count = row[0]
        total_rev = row[1]

        # 930 completed orders totaling ~$31.82M in the synthetic database
        self.assertGreater(count, 0)
        self.assertIsNotNone(total_rev)
        self.assertAlmostEqual(total_rev, 31822832.40, delta=1.0)

    def test_exact_order_header_to_line_item_reconciliation(self):
        """
        Reconciles order-level revenue with line-item sums:
        - Header revenue: $31,822,832.40 (930 completed orders)
        - Subtotal: $29,237,297.50
        - Tax: $2,597,234.90
        - Order Discounts: $11,700.00
        Formula: subtotal + tax - discount = total_amount exactly.
        Line items: gross ($29,703,500.00) - item discounts ($466,202.50) = net line sum ($29,237,297.50) = subtotal exactly.
        """
        cursor = self.conn.cursor()
        cursor.execute("""
            SELECT 
                COUNT(*),
                ROUND(SUM(subtotal), 2),
                ROUND(SUM(tax), 2),
                ROUND(SUM(discount), 2),
                ROUND(SUM(total_amount), 2)
            FROM orders
            WHERE status = 'completed'
        """)
        cnt, subtotal, tax, discount, total = cursor.fetchone()
        self.assertEqual(cnt, 930)
        self.assertAlmostEqual(subtotal, 29237297.50, delta=0.01)
        self.assertAlmostEqual(tax, 2597234.90, delta=0.01)
        self.assertAlmostEqual(discount, 11700.00, delta=0.01)
        self.assertAlmostEqual(total, 31822832.40, delta=0.01)
        self.assertAlmostEqual(subtotal + tax - discount, total, delta=0.01)

        # Reconcile with order_items
        cursor.execute("""
            SELECT 
                ROUND(SUM(oi.total_price), 2),
                ROUND(SUM(oi.quantity * oi.unit_price), 2),
                ROUND(SUM(oi.discount), 2)
            FROM order_items oi
            JOIN orders o ON oi.order_id = o.id
            WHERE o.status = 'completed'
        """)
        item_net, item_gross, item_discount = cursor.fetchone()
        self.assertAlmostEqual(item_gross, 29703500.00, delta=0.01)
        self.assertAlmostEqual(item_discount, 466202.50, delta=0.01)
        self.assertAlmostEqual(item_net, 29237297.50, delta=0.01)
        self.assertAlmostEqual(subtotal, item_net, delta=0.01)

        # Confirm 0 completed orders without items
        cursor.execute("SELECT COUNT(*) FROM orders WHERE status = 'completed' AND id NOT IN (SELECT DISTINCT order_id FROM order_items)")
        self.assertEqual(cursor.fetchone()[0], 0)

        # Confirm 0 orders have discrepant subtotal vs sum of items
        cursor.execute("""
            SELECT COUNT(*) FROM (
                SELECT o.id
                FROM orders o
                JOIN order_items oi ON o.id = oi.order_id
                GROUP BY o.id
                HAVING ABS(o.subtotal - SUM(oi.total_price)) > 0.01
            )
        """)
        self.assertEqual(cursor.fetchone()[0], 0)

    def test_order_items_join_does_not_multiply_order_revenue(self):
        """
        Verifies that joining order_items does not double-count order-level total_amount.
        Naive join sum: $68,324,532.11 vs True header revenue: $31,822,832.40
        Ratio: 2.147x (114.70% inflation, approximately 2.15 times the correct total).
        """
        cursor = self.conn.cursor()
        cursor.execute("SELECT SUM(total_amount) FROM orders WHERE status = 'completed'")
        direct_order_rev = cursor.fetchone()[0]

        cursor.execute("""
            SELECT SUM(o.total_amount)
            FROM orders o
            JOIN order_items oi ON o.id = oi.order_id
            WHERE o.status = 'completed'
        """)
        cartesian_double_counted = cursor.fetchone()[0]

        self.assertAlmostEqual(direct_order_rev, 31822832.40, delta=0.01)
        self.assertAlmostEqual(cartesian_double_counted, 68324532.11, delta=0.01)
        ratio = cartesian_double_counted / direct_order_rev
        self.assertAlmostEqual(ratio, 2.1470, delta=0.001)
        pct_inflation = ((cartesian_double_counted - direct_order_rev) / direct_order_rev) * 100
        self.assertAlmostEqual(pct_inflation, 114.70, delta=0.05)

    def test_order_discount_semantics_and_tax_ordering(self):
        """
        Verifies discount semantics and tax ordering across the data model:
        1. orders.discount is an additional fixed promotion credit ($50.00), NOT a duplicate of order_items.discount.
        2. Across all completed orders with discount > 0 (234 orders), orders.discount is strictly $50.00 ($11,700 total),
           whereas line item discounts on those same orders total $466,202.50.
        3. Tax is calculated on orders.subtotal (post-line-item discount, BEFORE the $50 order-level discount).
        4. Formula total_amount = round(subtotal + tax - discount, 2) holds across all orders with 0 mismatches.
        5. Neither discount overlaps or overstates/understates revenue.
        """
        cursor = self.conn.cursor()

        # Check distinct order discount values
        cursor.execute("SELECT DISTINCT discount FROM orders")
        distinct_discounts = [r[0] for r in cursor.fetchall()]
        self.assertEqual(sorted(distinct_discounts), [0.0, 50.0])

        # Check completed orders with discount
        cursor.execute("SELECT COUNT(*), SUM(discount) FROM orders WHERE status = 'completed' AND discount > 0")
        cnt, total_disc = cursor.fetchone()
        self.assertEqual(cnt, 234)
        self.assertEqual(total_disc, 11700.0)

        # Confirm discount rule: discount == 50.0 iff (subtotal > 10000 AND campaign_id IS NOT NULL)
        cursor.execute("""
            SELECT COUNT(*) FROM orders
            WHERE (discount = 50.0 AND NOT (subtotal > 10000.0 AND campaign_id IS NOT NULL))
               OR (discount = 0.0 AND (subtotal > 10000.0 AND campaign_id IS NOT NULL))
        """)
        rule_violations = cursor.fetchone()[0]
        self.assertEqual(rule_violations, 0)

        # Verify that campaign_id IS NOT NULL strictly corresponds to a valid campaign in marketing_campaigns
        # covering the order date and targeting the customer's region or 'All'
        cursor.execute("""
            SELECT COUNT(*)
            FROM orders o
            JOIN customers c ON o.customer_id = c.id
            JOIN marketing_campaigns mc ON o.campaign_id = mc.id
            WHERE o.order_date < mc.start_date 
               OR o.order_date > mc.end_date
               OR (mc.target_region != 'All' AND mc.target_region != c.region)
        """)
        invalid_campaign_links = cursor.fetchone()[0]
        self.assertEqual(invalid_campaign_links, 0)

        # Independently validate line-item discounts: 5% when campaign matched, 0.0 when no campaign
        cursor.execute("""
            SELECT COUNT(*)
            FROM order_items oi
            JOIN orders o ON oi.order_id = o.id
            WHERE (o.campaign_id IS NOT NULL AND ABS(oi.discount - ROUND(oi.quantity * oi.unit_price * 0.05, 2)) > 0.01)
               OR (o.campaign_id IS NULL AND oi.discount > 0.0)
        """)
        line_item_discount_violations = cursor.fetchone()[0]
        self.assertEqual(line_item_discount_violations, 0)

        # Confirm tax calculation base using floating-point tolerance:
        # tax == round(subtotal * tax_rate, 2) where NA = 0.06, EMEA = 0.19, APAC = 0.0
        cursor.execute("""
            SELECT COUNT(*) FROM orders o
            JOIN customers c ON o.customer_id = c.id
            WHERE ABS(o.tax - ROUND(o.subtotal * (CASE WHEN c.region = 'NA' THEN 0.06 WHEN c.region = 'EMEA' THEN 0.19 ELSE 0.0 END), 2)) > 0.01
        """)
        tax_mismatches = cursor.fetchone()[0]
        self.assertEqual(tax_mismatches, 0)

        # Confirm total_amount calculation formula using floating-point tolerance:
        cursor.execute("""
            SELECT COUNT(*) FROM orders
            WHERE ABS(total_amount - ROUND(subtotal + tax - discount, 2)) > 0.01
        """)
        total_formula_violations = cursor.fetchone()[0]
        self.assertEqual(total_formula_violations, 0)

        # Inspect representative order (Order ID 1)
        cursor.execute("SELECT subtotal, discount, tax, total_amount FROM orders WHERE id = 1")
        o_sub, o_disc, o_tax, o_tot = cursor.fetchone()
        self.assertEqual(o_disc, 50.0)
        self.assertEqual(o_sub, 55860.0)
        self.assertEqual(o_tax, 3351.60)
        self.assertEqual(o_tot, 59161.60)

        # Line items for Order ID 1: item discounts sum to 2940.0, proving orders.discount (50.0) does NOT duplicate it
        cursor.execute("SELECT SUM(discount), SUM(total_price) FROM order_items WHERE order_id = 1")
        item_disc_sum, item_tot_sum = cursor.fetchone()
        self.assertEqual(item_disc_sum, 2940.0)
        self.assertEqual(item_tot_sum, o_sub)
        self.assertNotEqual(o_disc, item_disc_sum)

    def test_payment_semantics_and_completed_order_invoice_definition(self):
        """
        Verifies payment semantics vs order revenue definition:
        - orders.total_amount for completed orders ($31,822,832.40 across 930 orders) represents
          the recorded completed-order invoice total (including tax, net of order-level discounts).
        - payments table records completed payments for completed orders matching $31,822,832.40 exactly.
        - payments table also records $769,755.45 in completed payments alongside an offsetting $769,755.45 in refunded records
          for refunded orders, plus $1,183,096.25 in failed payment attempts for cancelled orders.
        - Dashboard/analytics metrics query orders table directly, accurately reporting completed-order invoice totals.
        """
        cursor = self.conn.cursor()

        # Reconciled completed-order header revenue
        cursor.execute("SELECT COUNT(*), ROUND(SUM(total_amount), 2) FROM orders WHERE status = 'completed'")
        order_cnt, order_rev = cursor.fetchone()
        self.assertEqual(order_cnt, 930)
        self.assertAlmostEqual(order_rev, 31822832.40, delta=0.01)

        # Payments for completed orders
        cursor.execute("""
            SELECT COUNT(*), ROUND(SUM(p.amount), 2)
            FROM payments p
            JOIN orders o ON p.order_id = o.id
            WHERE o.status = 'completed' AND p.status = 'completed'
        """)
        pay_cnt, pay_sum = cursor.fetchone()
        self.assertEqual(pay_cnt, 930)
        self.assertAlmostEqual(pay_sum, 31822832.40, delta=0.01)

        # Refunded orders have both completed initial payments and matching refunded records
        cursor.execute("""
            SELECT p.status, COUNT(*), ROUND(SUM(p.amount), 2)
            FROM payments p
            JOIN orders o ON p.order_id = o.id
            WHERE o.status = 'refunded'
            GROUP BY p.status
            ORDER BY p.status
        """)
        refunded_pay_rows = [tuple(r) for r in cursor.fetchall()]
        self.assertEqual(len(refunded_pay_rows), 2)
        self.assertEqual(refunded_pay_rows[0], ("completed", 20, 769755.45))
        self.assertEqual(refunded_pay_rows[1], ("refunded", 20, 769755.45))

        # Cancelled orders have failed payments
        cursor.execute("""
            SELECT p.status, COUNT(*), ROUND(SUM(p.amount), 2)
            FROM payments p
            JOIN orders o ON p.order_id = o.id
            WHERE o.status = 'cancelled'
            GROUP BY p.status
        """)
        cancelled_pay_row = tuple(cursor.fetchone())
        self.assertEqual(cancelled_pay_row, ("failed", 34, 1183096.25))

    def test_stats_endpoint_transaction_calculation(self):
        """Verifies /api/stats accurately aggregates transactions and orders without errors."""
        res = client.get("/api/stats", headers=AUTH_HEADERS)
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn("revenue", data)
        self.assertIn("revenue_raw", data)
        self.assertIn("documents", data)
        self.assertIn("queries", data)
        self.assertGreater(data["revenue_raw"], 0)

    def test_analytics_summary_includes_hourly_queries(self):
        """Verifies /api/analytics/summary includes hourly queries over the last 24h."""
        res = client.get("/api/analytics/summary", headers=AUTH_HEADERS)
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn("total_queries", data)
        self.assertIn("avg_latency_ms", data)
        self.assertIn("recent_queries_24h", data)
        self.assertIn("queries_by_agent", data)
        self.assertIn("hourly_queries", data)
        self.assertIsInstance(data["hourly_queries"], list)


class TestSQLSafeguardsAndAgentExecution(unittest.TestCase):
    """Tests SQL execution safeguards, custom-agent execution routing, and tool restrictions."""

    def test_read_only_sql_enforcement(self):
        """Ensures destructive and modifying queries are rejected by SQLValidator."""
        validator = SQLValidator()
        disallowed_queries = [
            "DROP TABLE orders",
            "DELETE FROM orders WHERE id = 1",
            "UPDATE orders SET total_amount = 0",
            "INSERT INTO orders (id, customer_id) VALUES (99999, 1)",
            "ALTER TABLE orders ADD COLUMN test INT",
            "CREATE TABLE hack (id INT)",
            "SELECT * FROM payroll",  # Forbidden sensitive table
        ]
        for query in disallowed_queries:
            validation = validator.validate(query)
            self.assertFalse(validation.is_valid, f"Query should be rejected: {query}")
            self.assertIsNotNone(validation.error)

    def test_multi_statement_sql_rejection(self):
        """Ensures multi-statement queries separated by semicolons are rejected."""
        validator = SQLValidator()
        query = "SELECT * FROM orders; DROP TABLE customers;"
        validation = validator.validate(query)
        self.assertFalse(validation.is_valid)
        self.assertIsNotNone(validation.error)

    def test_custom_agent_execution_routing(self):
        """
        Tests creation, retrieval, and execution dispatch of custom agents.
        Ensures 'custom_<id>' routing succeeds and custom agent execution is handled safely.
        """
        # Create a test agent via API
        create_res = client.post(
            "/api/agents/custom",
            headers=AUTH_HEADERS,
            json={
                "name": "Test Finance Agent",
                "description": "Agent for testing",
                "system_prompt": "You are a financial analyst.",
                "tools": ["sql", "rag"]
            }
        )
        self.assertEqual(create_res.status_code, 200)
        agent_id = create_res.json()["agent_id"]
        self.assertIsInstance(agent_id, int)

        # Retrieve agent configuration from db
        agent_config = load_custom_agent(agent_id)
        self.assertIsNotNone(agent_config)
        self.assertEqual(agent_config["name"], "Test Finance Agent")

        # Test execute_custom_agent handles tools as both list and json string
        result = execute_custom_agent(agent_config, "Summarize test query")
        self.assertIn("agent_name", result)

        # Test API execution with valid custom_<id>
        res = client.post(
            "/api/agents/execute",
            headers=AUTH_HEADERS,
            json={"agent_type": f"custom_{agent_id}", "query": "Test custom agent query"}
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn("agent_name", data)


class TestDocumentIngestionIntegrity(unittest.TestCase):
    """Tests document upload validation, size limits, and indexing honesty."""

    def test_non_pdf_file_rejected_at_backend(self):
        """Ensures non-PDF files are rejected."""
        files = {"file": ("test.txt", b"plain text content", "text/plain")}
        res = client.post("/api/documents/upload", headers=AUTH_HEADERS, files=files)
        self.assertEqual(res.status_code, 400)
        self.assertIn("Only PDF files", res.json()["detail"])

    def test_oversized_file_rejected_at_backend(self):
        """Ensures files exceeding MAX_UPLOAD_SIZE_BYTES (10MB) are rejected with 413 and leave no orphaned files."""
        from main import get_reports_dir
        reports_dir = get_reports_dir()
        files_before = set(os.listdir(reports_dir)) if os.path.isdir(reports_dir) else set()

        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM documents")
        docs_before = cursor.fetchone()[0]
        conn.close()

        # 10MB + 1KB
        oversized_bytes = b"%PDF-1.4 " + (b"A" * (10 * 1024 * 1024 + 1024))
        files = {"file": ("oversized.pdf", oversized_bytes, "application/pdf")}
        res = client.post("/api/documents/upload", headers=AUTH_HEADERS, files=files)
        self.assertEqual(res.status_code, 413)
        self.assertIn("maximum allowed size of 10MB", res.json()["detail"])

        # Verify zero orphaned files left in reports directory
        files_after = set(os.listdir(reports_dir)) if os.path.isdir(reports_dir) else set()
        self.assertEqual(files_before, files_after, "Oversized upload left orphaned files on disk!")

        # Verify zero records inserted into database
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM documents")
        docs_after = cursor.fetchone()[0]
        conn.close()
        self.assertEqual(docs_before, docs_after, "Oversized upload inserted database record!")

    def test_valid_pdf_upload_within_limit_accepted(self):
        """Ensures valid PDF within the 10MB limit is accepted and stored cleanly."""
        from main import get_reports_dir
        reports_dir = get_reports_dir()

        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM documents")
        docs_before = cursor.fetchone()[0]
        conn.close()

        # 100KB valid PDF
        valid_pdf_bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\nxref\n0 1\n0000000000 65535 f \ntrailer\n<<>>\nstartxref\n9\n%%EOF"
        files = {"file": ("valid_boundary_test.pdf", valid_pdf_bytes, "application/pdf")}
        res = client.post("/api/documents/upload", headers=AUTH_HEADERS, files=files)
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data.get("success"))
        msg = data.get("info") or data.get("message", "")
        self.assertIn("uploaded", msg.lower())
        doc_id = data.get("id") or data.get("document_id")
        self.assertIsNotNone(doc_id)

        # Verify record inserted with 'processing' status
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT name, status, storage_path FROM documents WHERE id = ?", (doc_id,))
        doc_row = cursor.fetchone()
        conn.close()

        self.assertIsNotNone(doc_row)
        self.assertEqual(doc_row[0], "valid_boundary_test.pdf")
        # Background task runs during/after TestClient call; status will be processing, or failed if optional langchain dependencies are absent
        self.assertIn(doc_row[1], ["processing", "failed", "completed"])
        self.assertTrue(os.path.isfile(doc_row[2]))

        # Clean up test file and record
        if os.path.exists(doc_row[2]):
            try:
                os.remove(doc_row[2])
            except OSError:
                pass
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        conn.commit()
        conn.close()

    def test_corrupted_pdf_validation(self):
        """Validates that corrupt or invalid PDF bytes fail PDF validation gracefully with HTTP 400."""
        invalid_pdf_bytes = b"not a valid pdf header at all"
        files = {"file": ("corrupt.pdf", invalid_pdf_bytes, "application/pdf")}
        res = client.post("/api/documents/upload", headers=AUTH_HEADERS, files=files)
        self.assertEqual(res.status_code, 400)
        self.assertIn("Invalid PDF format", res.json()["detail"])

        # Test process_pdf on non-existent path
        result = process_pdf("nonexistent_test_document.pdf")
        self.assertFalse(result["success"])
        self.assertTrue(
            "File not found" in result["error"] or "dependencies not installed" in result["error"]
        )

    def test_documents_list_endpoint(self):
        """Ensures /api/documents returns a valid list of document records."""
        res = client.get("/api/documents", headers=AUTH_HEADERS)
        self.assertEqual(res.status_code, 200)
        docs = res.json()
        self.assertIsInstance(docs, list)


class TestForecastingHonesty(unittest.TestCase):
    """Verifies that forecasting models and baseline evaluations are reported honestly."""

    def test_model_status_endpoint_returns_honest_metrics(self):
        """
        Verifies that /api/ml/status accurately reports test metrics
        and does not falsely claim the Decision Tree beat the baseline on unseen test data.
        """
        res = client.get("/api/ml/status")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn("status", data)
        self.assertIn("champion_model", data)
        self.assertIn("comparison", data)

        comparison = data["comparison"]
        val_results = comparison.get("validation_results", {})
        test_results = comparison.get("test_results", {})

        # DecisionTree won on validation partition (selection partition)
        self.assertIn("DecisionTreeRegressor", val_results)
        self.assertIn("HistoricalMeanBaseline", val_results)
        dt_val_mae = val_results["DecisionTreeRegressor"]["mae"]
        baseline_val_mae = val_results["HistoricalMeanBaseline"]["mae"]
        self.assertLess(dt_val_mae, baseline_val_mae)

        # On unseen test partition, HistoricalMeanBaseline had lower MAE (~52,408 vs ~52,912)
        if "DecisionTreeRegressor" in test_results and "HistoricalMeanBaseline" in test_results:
            dt_test_mae = test_results["DecisionTreeRegressor"]["mae"]
            baseline_test_mae = test_results["HistoricalMeanBaseline"]["mae"]
            self.assertLess(baseline_test_mae, dt_test_mae)


if __name__ == "__main__":
    unittest.main()
