import math
import os
import re
import time
import unittest
from contextlib import closing
from decimal import ROUND_HALF_UP, Decimal
from itertools import product
from pathlib import Path

import pymssql


ROOT = Path(__file__).resolve().parents[1]
ASSESS = "EXEC DBMaintenance.dbo.AssessIndexMaintenance @DBName = N'YourDatabase'"
STATS_ACTION = "REVIEW STATISTICS UPDATE"


def connect(database):
    return pymssql.connect(
        server="127.0.0.1", port=os.environ["AIM_SQL_PORT"], user="sa",
        password=os.environ["MSSQL_SA_PASSWORD"], database=database,
        autocommit=True, login_timeout=3, timeout=30, as_dict=True,
    )


def query(connection, sql):
    """Preserve empty result sets and consume every set before returning."""
    results = []
    with connection.cursor() as cursor:
        cursor.execute(sql)
        while True:
            if cursor.description is not None:
                results.append(cursor.fetchall())
            if not cursor.nextset():
                return results


def run_script(connection, path):
    for batch in re.split(r"(?im)^GO[ \t]*$", path.read_text(encoding="utf-8-sig")):
        if batch.strip():
            query(connection, batch)


class AssessmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        deadline = time.monotonic() + 120
        while True:
            try:
                connection = connect("master")
                break
            except pymssql.OperationalError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(2)
        with closing(connection):
            run_script(connection, ROOT / "tests/setup.sql")
        with closing(connect("DBMaintenance")) as admin:
            run_script(admin, ROOT / "dbo.AssessIndexMaintenance.sql")

    def setUp(self):
        self.connection = connect("DBMaintenance")
        self.addCleanup(self.connection.close)

    def sql(self, statement):
        return query(self.connection, statement)

    def assert_stale_stats_candidate(self, actions):
        self.assertFalse(any(row["TableName"] == "OrderNotes" for row in actions))
        [action] = [row for row in actions if row["ObjectName"] == "Orders_Status"]
        self.assertEqual(action["Action"], STATS_ACTION)
        self.assertEqual(action["ObjectType"], "STATISTICS")
        self.assertEqual(action["StatsModifications"], 1200)
        self.assertEqual(action["StatsModificationPct"], Decimal("50.00"))
        for column in ("PotentialMiB", "PotentialReductionPct", "partition_number"):
            self.assertIsNone(action[column])

    def test_readme_examples(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        expected_modes = ("default", "candidates", "table", "metadata", "ag")
        examples = re.findall(r"(?ms)^```sql[ \t]*\n(.*?)^```[ \t]*$", readme)
        self.assertEqual(len(examples), len(expected_modes))
        for mode, example in zip(expected_modes, examples):
            with self.subTest(example=mode):
                if mode == "ag":
                    self.assertRegex(example, r"@AllowReadableSecondary\s*=\s*1")
                    self.skipTest("Requires a readable AG secondary")

                results = self.sql(example)
                if mode == "candidates":
                    [actions] = results
                    self.assert_stale_stats_candidate(actions)
                    continue

                [[coverage], [index], stats, actions] = results
                self.assertEqual(coverage["DatabaseName"], "YourDatabase")
                self.assertEqual(coverage["ReplicaRole"], "NOT IN AG")
                self.assertEqual(coverage["MinLeafPages"], 1000)
                self.assertEqual(coverage["EligiblePartitions"], 1)
                self.assertEqual(coverage["SelectedPartitions"], 1)
                self.assertEqual(index["IndexName"], "PK_Orders")
                self.assertEqual(index["MetadataRows"], 2400)
                self.assertGreaterEqual(index["MetadataLeafPages"], 1000)
                self.assert_stale_stats_candidate(actions)

                stats_scope = {(row["SchemaName"], row["TableName"]) for row in stats}
                if mode == "table":
                    self.assertEqual(coverage["MaxPartitions"], 10)
                    self.assertEqual(stats_scope, {("dbo", "Orders")})
                else:
                    self.assertEqual(coverage["MaxPartitions"], 100)
                    self.assertEqual(stats_scope, {
                        ("dbo", "Orders"), ("dbo", "OrderNotes"), ("archive", "Orders"),
                    })
                if mode == "metadata":
                    self.assertEqual(coverage["MeasuredPartitions"], 0)
                    self.assertIsNone(coverage["MissingMeasurements"])
                    self.assertIsNone(coverage["PhysicalFinishedUTC"])
                    self.assertEqual(index["PhysicalStatsStatus"], "NOT REQUESTED")
                    for column in ("LeafPages", "Density", "Fragmentation",
                                   "PotentialLeafPages", "ReservePotentialLeafPages"):
                        self.assertIsNone(index[column])
                    self.assertEqual({row["Action"] for row in actions}, {STATS_ACTION})
                else:
                    self.assertEqual(coverage["ScanModeRequested"], "SAMPLED")
                    self.assertEqual(coverage["MeasuredPartitions"], 1)
                    self.assertEqual(coverage["MissingMeasurements"], 0)
                    self.assertEqual(index["PhysicalStatsStatus"], "COLLECTED")
                    self.assertTrue(0 < index["Density"] <= 100)

    def test_empty_scope_reports_zero_coverage(self):
        [[coverage], indexes, stats, actions] = self.sql(
            ASSESS + ", @SchemaName = N'missing';"
        )
        for column in ("InventoryPartitions", "EligiblePartitions", "SelectedPartitions",
                       "MeasuredPartitions", "MissingMeasurements"):
            self.assertEqual(coverage[column], 0)
        self.assertEqual((indexes, stats, actions), ([], [], []))

    def test_redeployment_alters_existing_procedure(self):
        metadata = """
            SELECT object_id, OBJECT_DEFINITION(object_id) AS definition
            FROM sys.procedures WHERE object_id = OBJECT_ID(N'dbo.AssessIndexMaintenance');
        """
        [[original]] = self.sql(metadata)
        try:
            self.sql("ALTER PROCEDURE dbo.AssessIndexMaintenance AS SELECT -1 AS Stub;")
            run_script(self.connection, ROOT / "dbo.AssessIndexMaintenance.sql")
            self.assertEqual(self.sql(metadata), [[original]])
            self.assert_stale_stats_candidate(self.sql(ASSESS + ", @OutputMode = 2;")[0])
        finally:
            run_script(self.connection, ROOT / "dbo.AssessIndexMaintenance.sql")

    def test_metadata_limits_and_index_filter(self):
        [[coverage], indexes, stats, _] = self.sql(
            ASSESS + ", @MinLeafPages = 1, @MaxPartitions = NULL, @IncludePhysicalStats = 0;"
        )
        self.assertIsNone(coverage["MaxPartitions"])
        self.assertEqual(coverage["SelectedPartitions"], 3)
        self.assertEqual({row["IndexName"] for row in indexes},
                         {"PK_Orders", "IX_Orders_StatusCode", "PK_ArchiveOrders"})
        [[coverage], [largest], _, _] = self.sql(
            ASSESS + ", @MinLeafPages = 1, @MaxPartitions = 1, @IncludePhysicalStats = 0;"
        )
        self.assertEqual(coverage["EligiblePartitions"], 3)
        self.assertEqual(coverage["SelectedPartitions"], 1)
        self.assertEqual(largest["IndexName"], "PK_Orders")

        [[coverage], [index], filtered_stats, _] = self.sql(
            ASSESS + ", @MinLeafPages = 1, @IndexName = N'IX_Orders_StatusCode',"
            " @IncludePhysicalStats = 0;"
        )
        self.assertEqual(coverage["InventoryPartitions"], 1)
        self.assertEqual(index["IndexName"], "IX_Orders_StatusCode")
        self.assertEqual(filtered_stats, stats)

    def test_density_estimates(self):
        [[coverage], [index], _, _] = self.sql(ASSESS + ", @ScanMode = 'DETAILED';")
        [[measured]] = self.sql("""
            USE YourDatabase;
            SELECT page_count, CONVERT(decimal(12,8), avg_page_space_used_in_percent) AS density
            FROM sys.dm_db_index_physical_stats(DB_ID(), OBJECT_ID(N'dbo.Orders'), 1, 1, 'DETAILED')
            WHERE index_level = 0 AND alloc_unit_type_desc = 'IN_ROW_DATA';
        """)
        self.assertEqual(coverage["ScanModeRequested"], "DETAILED")
        self.assertEqual(index["LeafPages"], measured["page_count"])
        self.assertEqual(index["TargetDensity"], 95)
        self.assertEqual(index["ReserveTargetDensity"], 80)
        for target, savings in (("TargetDensity", "PotentialLeafPages"),
                                ("ReserveTargetDensity", "ReservePotentialLeafPages")):
            pages = measured["page_count"]
            expected = max(0, pages - math.ceil(pages * measured["density"] / index[target]))
            self.assertGreater(expected, 0)
            self.assertEqual(index[savings], expected)
        additional_pages = index["PotentialLeafPages"] - index["ReservePotentialLeafPages"]
        self.assertGreater(additional_pages, 0)
        self.assertEqual(index["AdditionalPotentialMiB"],
                         (Decimal(additional_pages) / 128).quantize(
                             Decimal("0.01"), rounding=ROUND_HALF_UP))

        [_, [clamped], _, _] = self.sql(ASSESS + ", @TargetDensity = 1;")
        self.assertEqual(clamped["PotentialLeafPages"], 0)
        self.assertEqual(clamped["ReservePotentialLeafPages"], 0)

    def create_action_output(self):
        self.sql("""
            CREATE TABLE #AIMActionOutput (
                ServerName nvarchar(128), DatabaseName sysname, SchemaName sysname,
                TableName sysname, ObjectName sysname, ObjectType varchar(10),
                partition_number int, [Action] varchar(24), Reason varchar(40),
                [FillFactor] tinyint, Density decimal(6,2), Fragmentation decimal(6,2),
                PotentialMiB decimal(19,2), PotentialReductionPct decimal(6,2),
                UsageRowPresent bit, range_scan_count bigint, StatsModifications bigint,
                StatsModificationPct decimal(28,2), StatsNoRecompute bit,
                object_id int, IndexOrStatsID int
            );
        """)

    def test_output_mode_appends(self):
        self.create_action_output()
        self.sql("""
            INSERT #AIMActionOutput (DatabaseName, SchemaName, TableName, ObjectName)
            VALUES (N'YourDatabase', N'dbo', N'Orders', N'caller sentinel');
        """)
        options = ", @IncludePhysicalStats = 0, @OutputMode = "
        [expected] = self.sql(ASSESS + options + "2;")
        self.assert_stale_stats_candidate(expected)
        for _ in range(2):
            self.assertEqual(self.sql(ASSESS + options + "1;"), [])
        [rows] = self.sql("SELECT * FROM #AIMActionOutput;")
        self.assertEqual(sum(row["ObjectName"] == "caller sentinel" for row in rows), 1)
        self.assertCountEqual([row for row in rows if row["ObjectName"] != "caller sentinel"],
                              expected * 2)

    def test_parameter_matrix(self):
        all_indexes = ("PK_Orders", "IX_Orders_StatusCode", "PK_ArchiveOrders")
        all_tables = {("dbo", "Orders"), ("dbo", "OrderNotes"), ("archive", "Orders")}
        scopes = (
            ("", all_indexes, all_tables),
            (", @SchemaName = N'archive'", ("PK_ArchiveOrders",), {("archive", "Orders")}),
            (", @SchemaName = N'dbo', @TableName = N'Orders',"
             " @IndexName = N'IX_Orders_StatusCode'", ("IX_Orders_StatusCode",), {("dbo", "Orders")}),
            (", @TableName = N'missing'", (), set()),
        )
        self.create_action_output()
        for output, physical, scan, minimum, limit, scope in product(
            (0, 1, 2), (0, 1), ("SAMPLED", "DETAILED"), (1, 1000), ("NULL", "1"), scopes,
        ):
            filters, inventory, stats_scope = scope
            options = (
                f", @OutputMode = {output}, @IncludePhysicalStats = {physical},"
                f" @ScanMode = '{scan}', @MinLeafPages = {minimum}, @MaxPartitions = {limit}"
                + filters
            )
            with self.subTest(options=options):
                eligible = inventory if minimum == 1 else tuple(
                    name for name in inventory if name == "PK_Orders"
                )
                selected = eligible if limit == "NULL" else eligible[:1]
                results = self.sql(ASSESS + options)
                if output == 0:
                    [[coverage], indexes, stats, actions] = results
                    self.assertEqual(coverage["InventoryPartitions"], len(inventory))
                    self.assertEqual(coverage["EligiblePartitions"], len(eligible))
                    self.assertEqual(coverage["SelectedPartitions"], len(selected))
                    self.assertEqual(coverage["MeasuredPartitions"], len(selected) if physical else 0)
                    self.assertEqual(coverage["ScanModeRequested"], scan if physical else None)
                    self.assertCountEqual([row["IndexName"] for row in indexes], selected)
                    self.assertEqual({(row["SchemaName"], row["TableName"]) for row in stats}, stats_scope)
                    for row in indexes:
                        self.assertEqual(row["PhysicalStatsStatus"],
                                         "COLLECTED" if physical else "NOT REQUESTED")
                elif output == 1:
                    self.assertEqual(results, [])
                    [actions] = self.sql("SELECT * FROM #AIMActionOutput; DELETE #AIMActionOutput;")
                else:
                    [actions] = results

                if ("dbo", "Orders") in stats_scope:
                    self.assert_stale_stats_candidate(actions)
                else:
                    self.assertEqual(actions, [])
                for action in actions:
                    if action["ObjectType"] == "INDEX":
                        self.assertEqual(physical, 1)
                        self.assertIn(action["ObjectName"], selected)

    def test_standalone_secondary_opt_in(self):
        for physical in (0, 1):
            with self.subTest(physical=physical):
                options = f", @IncludePhysicalStats = {physical}"
                baseline = self.sql(ASSESS + options)
                opted_in = self.sql(ASSESS + options + ", @AllowReadableSecondary = 1")
                self.assertEqual(opted_in[0][0]["ReplicaRole"], "NOT IN AG")
                self.assertEqual(opted_in[0][0]["MeasuredPartitions"],
                                 baseline[0][0]["MeasuredPartitions"])
                self.assertCountEqual(opted_in[3], baseline[3])

    def test_invalid_calls(self):
        for statement, number in (
            (ASSESS + ", @MinLeafPages = 0;", 50202),
            (ASSESS + ", @MinLeafPages = NULL;", 50202),
            (ASSESS + ", @MaxPartitions = 0;", 50202),
            (ASSESS + ", @TargetDensity = 101;", 50202),
            (ASSESS + ", @TargetDensity = 0;", 50202),
            (ASSESS + ", @TargetDensity = NULL;", 50202),
            (ASSESS + ", @ScanMode = 'LIMITED';", 50202),
            (ASSESS + ", @ScanMode = NULL;", 50202),
            (ASSESS + ", @OutputMode = 3;", 50202),
            (ASSESS + ", @OutputMode = NULL;", 50202),
            (ASSESS + ", @IncludePhysicalStats = NULL;", 50202),
            (ASSESS + ", @AllowReadableSecondary = NULL;", 50202),
            (ASSESS + ", @OutputMode = 1;", 50206),
            (ASSESS.replace("YourDatabase", "master"), 50204),
            (ASSESS.replace("YourDatabase", "MissingDatabase"), 50204),
            ("SET IMPLICIT_TRANSACTIONS ON; " + ASSESS, 50200),
            ("BEGIN TRANSACTION; " + ASSESS, 50200),
        ):
            with self.subTest(statement=statement), closing(connect("DBMaintenance")) as session:
                with self.assertRaises(pymssql.Error) as error:
                    query(session, statement)
                self.assertEqual(error.exception.args[0], number)

    def test_caller_temp_table_is_preserved(self):
        self.sql("""
            CREATE TABLE #AIMPhysical (
                object_id int, index_id int, partition_number int, LeafPages bigint,
                Density float, Fragmentation float, AvgFragmentPages float, Depth int,
                GhostRecords bigint, InspectedUTC datetime2(7)
            );
            INSERT #AIMPhysical (object_id) VALUES (42);
        """)
        with self.assertRaises(pymssql.Error) as error:
            self.sql(ASSESS)
        self.assertEqual(error.exception.args[0], 50203)
        self.assertEqual(self.sql("SELECT object_id FROM #AIMPhysical;"), [[{"object_id": 42}]])

    def test_standalone_read_only_target(self):
        self.sql("ALTER DATABASE YourDatabase SET READ_ONLY;")
        try:
            [[coverage], [index], _, actions] = self.sql(ASSESS)
            self.assertEqual(coverage["DatabaseUpdateability"], b"READ_ONLY")
            self.assertEqual(index["PhysicalStatsStatus"], "COLLECTED")
            self.assert_stale_stats_candidate(actions)
        finally:
            self.sql("ALTER DATABASE YourDatabase SET READ_WRITE;")

    def test_before_and_after_maintenance(self):
        run_script(self.connection, ROOT / "tests/maintenance-scenario.sql")
        assess = (
            "EXEC DBMaintenance.dbo.AssessIndexMaintenance @DBName = N'MaintenanceScenario',"
            " @MinLeafPages = 1, @ScanMode = 'DETAILED';"
        )
        snapshot = """
            SELECT COUNT_BIG(*) AS rows, CHECKSUM_AGG(BINARY_CHECKSUM(*)) AS data_checksum
            FROM dbo.Orders WITH (INDEX(PK_ScenarioOrders));

            SELECT i.name, i.fill_factor, i.is_disabled, p.hobt_id, p.partition_id,
                   d.in_row_data_page_count
            FROM sys.indexes AS i
            JOIN sys.partitions AS p ON p.object_id = i.object_id AND p.index_id = i.index_id
            JOIN sys.dm_db_partition_stats AS d ON d.partition_id = p.partition_id
            WHERE i.object_id = OBJECT_ID(N'dbo.Orders')
            ORDER BY i.index_id, p.partition_number;

            SELECT s.name, sp.last_updated, sp.rows, sp.rows_sampled, sp.modification_counter
            FROM sys.stats AS s
            CROSS APPLY sys.dm_db_stats_properties(s.object_id, s.stats_id) AS sp
            WHERE s.object_id = OBJECT_ID(N'dbo.Orders')
            ORDER BY s.stats_id;
        """
        before = self.sql(snapshot)
        [_, [index], stats, actions] = self.sql(assess)
        self.assertGreaterEqual(index["Fragmentation"], 30)
        self.assertGreater(index["range_scan_count"], 0)
        stale = next(row for row in stats if row["StatsName"] == "Scenario_Status")
        self.assertEqual((stale["StatsRows"], stale["StatsModifications"]), (2000, 2000))
        self.assertCountEqual([(row["ObjectName"], row["Action"]) for row in actions], [
            ("PK_ScenarioOrders", "REVIEW INDEX MAINTENANCE"),
            ("PK_ScenarioOrders", STATS_ACTION),
            ("Scenario_Status", STATS_ACTION),
        ])
        self.assertEqual(self.sql(snapshot), before)

        # The test, acting as the DBA, applies maintenance between assessments.
        self.sql("""
            ALTER INDEX PK_ScenarioOrders ON dbo.Orders REBUILD;
            UPDATE STATISTICS dbo.Orders WITH FULLSCAN;
        """)
        after = self.sql(snapshot)
        self.assertEqual(after[0], before[0])
        [_, [index], stats, actions] = self.sql(assess)
        self.assertLess(index["Fragmentation"], 30)
        self.assertTrue(all(row["StatsRows"] == 4000 for row in stats))
        self.assertTrue(all(row["StatsModifications"] == 0 for row in stats))
        self.assertEqual(actions, [])
        self.assertEqual(self.sql(snapshot), after)


if __name__ == "__main__":
    unittest.main(verbosity=2)
