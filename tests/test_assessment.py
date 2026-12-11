"""Exercise the installed procedure against SQL Server using synthetic fixtures.

The README examples cover the public entry points. The matrix checks option
interactions, while named scenarios focus on one decision or caller concern at a time.
"""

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
ASSESS_BEHAVIOR = ASSESS.replace("YourDatabase", "BehaviorScenarios")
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
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql)
            while True:
                if cursor.description is not None:
                    results.append(cursor.fetchall())
                if not cursor.nextset():
                    return results
    except pymssql.Error as error:
        error.add_note(f"SQL submitted by the test:\n{sql.strip()}")
        raise


def run_script(connection, path):
    batches = re.split(r"(?im)^GO[ \t]*$", path.read_text(encoding="utf-8-sig"))
    for number, batch in enumerate(batches, start=1):
        if batch.strip():
            try:
                query(connection, batch)
            except pymssql.Error as error:
                raise RuntimeError(f"{path.relative_to(ROOT)}, SQL batch {number} failed. "
                                   "Check the SQL Server error above and the batch after GO.") from error


class AssessmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        deadline = time.monotonic() + 120
        while True:
            try:
                connection = connect("master")
                break
            except pymssql.OperationalError as error:
                if time.monotonic() >= deadline:
                    error.add_note("Setup could not log in to the disposable SQL Server within "
                                   "120 seconds. Check the container startup logs below.")
                    raise
                time.sleep(2)
        with closing(connection):
            run_script(connection, ROOT / "tests/setup.sql")
            run_script(connection, ROOT / "tests/behavior-scenarios.sql")
        with closing(connect("DBMaintenance")) as admin:
            run_script(admin, ROOT / "dbo.AssessIndexMaintenance.sql")

    def setUp(self):
        self.connection = connect("DBMaintenance")
        self.addCleanup(self.connection.close)

    def sql(self, statement):
        return query(self.connection, statement)

    def assert_stale_stats_candidate(self, actions):
        self.assertFalse(any(row["TableName"] == "OrderNotes" for row in actions),
                         "The clean OrderNotes heap statistics should not need maintenance.")
        matches = [row for row in actions if row["ObjectName"] == "Orders_Status"]
        self.assertEqual(len(matches), 1,
                         "Expected one Orders_Status candidate from tests/setup.sql "
                         f"after 1,200 changes to its leading column. Candidates: {actions!r}")
        [action] = matches
        self.assertEqual(action["Action"], STATS_ACTION)
        self.assertEqual(action["ObjectType"], "STATISTICS")
        self.assertEqual(action["StatsModifications"], 1200)
        self.assertEqual(action["StatsModificationPct"], Decimal("50.00"))
        for column in ("PotentialMiB", "PotentialReductionPct", "partition_number"):
            self.assertIsNone(action[column], f"Statistics candidates should leave {column} NULL.")

    def test_readme_examples(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        modes_by_heading = {
            "Getting started": "default",
            "Just show me what needs attention": "candidates",
            "Assess a specific table or index": "table",
            "Skip physical inspection": "metadata",
            "Assess a readable Availability Group secondary": "ag",
        }
        heading = ""
        examples = {}
        tokens = re.finditer(
            r"(?ms)^#{1,6}[ \t]+(?P<heading>[^\n]+)$|"
            r"^```(?P<language>[^\n]*)\n(?P<body>.*?)^```[ \t]*$",
            readme,
        )
        for token in tokens:
            if token["heading"] is not None:
                heading = token["heading"].strip()
            elif token["language"].strip().lower() == "sql":
                self.assertNotIn(heading, examples,
                                 f"README.md section '{heading}' contains multiple SQL examples. "
                                 "Give each example its own section and expectation.")
                examples[heading] = token["body"]
        self.assertCountEqual(examples.keys(), modes_by_heading.keys(),
                              "README.md SQL examples and test expectations differ. "
                              "Map each example heading to its expected behavior or an explicit skip.")
        for heading, example in examples.items():
            mode = modes_by_heading[heading]
            with self.subTest(section=heading):
                if mode == "ag":
                    self.assertRegex(example, r"@AllowReadableSecondary\s*=\s*1")
                    self.skipTest("Requires a readable AG secondary")

                results = self.sql(example)
                expected_sets = 1 if mode == "candidates" else 4
                self.assertEqual(len(results), expected_sets,
                                 f"README.md section '{heading}' returned the wrong number of reports.")
                if mode == "candidates":
                    [actions] = results
                    self.assert_stale_stats_candidate(actions)
                    continue

                coverage_rows, indexes, stats, actions = results
                self.assertEqual(len(coverage_rows), 1, "Expected one collection coverage row.")
                self.assertEqual(len(indexes), 1,
                                 "Only PK_Orders clears the staged fixture's default page minimum.")
                [coverage], [index] = coverage_rows, indexes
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
        self.assertEqual((indexes, stats, actions), ([], [], []),
                         "An unmatched schema should keep all three detail reports empty.")

    def test_redeployment_alters_existing_procedure(self):
        metadata = """
            SELECT object_id, OBJECT_DEFINITION(object_id) AS definition
            FROM sys.procedures WHERE object_id = OBJECT_ID(N'dbo.AssessIndexMaintenance');
        """
        [[original]] = self.sql(metadata)
        try:
            self.sql("ALTER PROCEDURE dbo.AssessIndexMaintenance AS SELECT -1 AS Stub;")
            run_script(self.connection, ROOT / "dbo.AssessIndexMaintenance.sql")
            self.assertEqual(self.sql(metadata), [[original]],
                             "Redeployment should restore the definition on the existing object.")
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
        stats_identity = ("SchemaName", "TableName", "StatsName", "LeadingColumn")
        self.assertCountEqual(
            [tuple(row[column] for column in stats_identity) for row in filtered_stats],
            [tuple(row[column] for column in stats_identity) for row in stats],
            "An index-name filter should narrow physical assessment while preserving statistics scope.",
        )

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
            self.assertEqual(index[savings], expected,
                             f"{savings} must use {target}, round required pages up, and clamp savings.")
        additional_pages = index["PotentialLeafPages"] - index["ReservePotentialLeafPages"]
        self.assertGreater(additional_pages, 0)
        self.assertEqual(index["AdditionalPotentialMiB"],
                         (Decimal(additional_pages) / 128).quantize(
                             Decimal("0.01"), rounding=ROUND_HALF_UP))

        [_, [clamped], _, _] = self.sql(ASSESS + ", @TargetDensity = 1;")
        self.assertEqual(clamped["PotentialLeafPages"], 0)
        self.assertEqual(clamped["ReservePotentialLeafPages"], 0)

    def test_density_and_fill_factor_actions_use_distinct_savings(self):
        _, indexes, _, actions = self.sql(
            ASSESS_BEHAVIOR + ", @TableName = N'SparsePages', @ScanMode = 'DETAILED';"
        )
        self.assertEqual(len(indexes), 1, "Expected one clustered index from the SparsePages fixture.")
        [index] = indexes
        self.assertEqual(index["EffectiveFillFactor"], 20,
                         "Check the fill factor on PK_SparsePages in behavior-scenarios.sql.")
        fragmentation_candidate = index["Fragmentation"] >= 30 and (index["range_scan_count"] or 0) > 0
        self.assertFalse(fragmentation_candidate,
                         "SparsePages must qualify through density alone. Check its measured "
                         f"fragmentation ({index['Fragmentation']}%) and range-scan counter.")
        reserve = index["ReservePotentialLeafPages"]
        extra = index["PotentialLeafPages"] - reserve
        expected = {
            "REVIEW INDEX MAINTENANCE": (reserve, index["ReservePotentialLeafMiB"]),
            "REVIEW FILL FACTOR": (extra, index["AdditionalPotentialMiB"]),
        }
        for action, (pages, _) in expected.items():
            with self.subTest(action=action):
                self.assertGreaterEqual(pages, 128 * 128,
                                        "SparsePages must clear 128 MiB. Check leaf pages and density.")
        self.assertCountEqual(
            [(row["ObjectName"], row["ObjectType"], row["Action"]) for row in actions],
            [("PK_SparsePages", "INDEX", action) for action in expected],
            "An index qualifying under both density rules should produce one candidate per action.",
        )
        for row in actions:
            with self.subTest(action=row["Action"]):
                pages, mib = expected[row["Action"]]
                percentage = (Decimal(100 * pages) / index["LeafPages"]).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP,
                )
                self.assertEqual(row["PotentialMiB"], mib,
                                 "Index review shows reserve-aware savings. "
                                 "Fill-factor review shows additional savings.")
                self.assertEqual(row["PotentialReductionPct"], percentage,
                                 "Both action percentages use measured leaf pages as the denominator.")

    def test_statistics_candidate_thresholds(self):
        cases = (
            ("StatsBoundaries", "BelowCount", 999, "9.99", False),
            ("StatsBoundaries", "AtCount", 1000, "10.00", True),
            ("StatsPercent", "BelowPercent", 1248, "4.99", False),
            ("StatsPercent", "AtPercent", 1250, "5.00", True),
            ("StatsOverride", "BelowOverride", 99999, "4.76", False),
            ("StatsOverride", "AtOverride", 100000, "4.76", True),
        )
        _, _, stats, actions = self.sql(ASSESS_BEHAVIOR + ", @IncludePhysicalStats = 0;")
        observed = {(row["TableName"], row["StatsName"]): row for row in stats}
        candidates = [(row["TableName"], row["ObjectName"]) for row in actions
                      if row["Action"] == STATS_ACTION]
        for table, name, count, percentage, expected in cases:
            with self.subTest(table=table, statistic=name):
                self.assertIn((table, name), observed,
                              "Expected user-created statistics from behavior-scenarios.sql.")
                row = observed[(table, name)]
                self.assertEqual((row["StatsModifications"], row["StatsModificationPct"]),
                                 (count, Decimal(percentage)),
                                 "Check the fixture's baseline row count and leading-column updates.")
                self.assertEqual(candidates.count((table, name)), int(expected),
                                 f"Expected {'one' if expected else 'no'} statistics candidate "
                                 f"for {count:,} modifications at {percentage}%. "
                                 "Check the README screening criteria.")

    def test_partition_cap_selects_largest_partition(self):
        scope = (ASSESS_BEHAVIOR + ", @TableName = N'PartitionedOrders',"
                 " @MinLeafPages = 1, @IncludePhysicalStats = 0")
        _, inventory, _, _ = self.sql(scope + ", @MaxPartitions = NULL;")
        self.assertCountEqual([row["partition_number"] for row in inventory], [1, 2],
                              "Without a cap, both nonempty partitions of the same index should appear.")
        self.assertEqual({row["IndexName"] for row in inventory}, {"PK_PartitionedOrders"})
        pages = {row["partition_number"]: row["MetadataLeafPages"] for row in inventory}
        self.assertGreater(pages[2], pages[1],
                           "The fixture must have more leaf pages in partition 2 than partition 1.")
        [[coverage], selected, _, _] = self.sql(scope + ", @MaxPartitions = 1;")
        self.assertEqual(coverage["EligiblePartitions"], 2,
                         "The partition cap limits selection, leaving both partitions eligible.")
        self.assertEqual([row["partition_number"] for row in selected], [2],
                         "A cap of one should select the largest partition by metadata leaf pages.")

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
            self.assertEqual(self.sql(ASSESS + options + "1;"), [],
                             "Mode 1 should append without emitting a result set.")
        [rows] = self.sql("SELECT * FROM #AIMActionOutput;")
        self.assertEqual(sum(row["ObjectName"] == "caller sentinel" for row in rows), 1,
                         "Mode 1 must preserve the original row in the caller's table.")
        self.assertCountEqual([row for row in rows if row["ObjectName"] != "caller sentinel"],
                              expected * 2, "Two mode 1 calls should append two copies of the candidates.")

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
                    self.assertEqual(len(results), 4,
                                     "Mode 0 should return coverage, indexes, statistics, and candidates.")
                    [[coverage], indexes, stats, actions] = results
                    self.assertEqual(coverage["InventoryPartitions"], len(inventory))
                    self.assertEqual(coverage["EligiblePartitions"], len(eligible))
                    self.assertEqual(coverage["SelectedPartitions"], len(selected))
                    self.assertEqual(coverage["MeasuredPartitions"], len(selected) if physical else 0)
                    self.assertEqual(coverage["ScanModeRequested"], scan if physical else None)
                    self.assertCountEqual([row["IndexName"] for row in indexes], selected,
                                          "Expected fixture indexes after filtering and applying the cap.")
                    self.assertEqual({(row["SchemaName"], row["TableName"]) for row in stats}, stats_scope,
                                     "Statistics scope depends on schema and table filters.")
                    for row in indexes:
                        self.assertEqual(row["PhysicalStatsStatus"],
                                         "COLLECTED" if physical else "NOT REQUESTED")
                elif output == 1:
                    self.assertEqual(results, [], "Mode 1 returns candidates through #AIMActionOutput.")
                    [actions] = self.sql("SELECT * FROM #AIMActionOutput; DELETE #AIMActionOutput;")
                else:
                    self.assertEqual(len(results), 1, "Mode 2 should return only candidates.")
                    [actions] = results

                if ("dbo", "Orders") in stats_scope:
                    self.assert_stale_stats_candidate(actions)
                else:
                    self.assertEqual(actions, [], "This fixture scope has no review candidates.")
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
                self.assertEqual(error.exception.args[0], number,
                                 f"Expected SQL Server error {number} for this rejected call. "
                                 f"Server reported: {error.exception}")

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
        ], "Before maintenance, expect one fragmentation candidate and two stale statistics.")

        # Compare the recommendation and savings. DMV counters can change
        # between calls even when the assessment reaches the same conclusion.
        fields = ("SchemaName", "TableName", "ObjectName", "ObjectType",
                  "partition_number", "Action", "PotentialMiB", "PotentialReductionPct")
        expected = [tuple(row[field] for field in fields) for row in actions]
        self.create_action_output()
        for mode in (1, 2):
            with self.subTest(output_mode=mode):
                results = self.sql(assess.rstrip(";") + f", @OutputMode = {mode};")
                if mode == 1:
                    self.assertEqual(results, [], "Append mode should emit no result sets.")
                    results = self.sql("SELECT * FROM #AIMActionOutput;")
                self.assertEqual(len(results), 1, "Expected one source of candidate rows.")
                [candidate_rows] = results
                self.assertCountEqual([tuple(row[field] for field in fields) for row in candidate_rows],
                                      expected, f"Mode {mode} should deliver the same candidates as mode 0.")
        for label, actual, original in zip(("table data", "index metadata", "statistics state"),
                                           self.sql(snapshot), before):
            self.assertEqual(actual, original, f"Assessment changed {label} before maintenance.")

        # The test, acting as the DBA, applies maintenance between assessments.
        self.sql("""
            ALTER INDEX PK_ScenarioOrders ON dbo.Orders REBUILD;
            UPDATE STATISTICS dbo.Orders WITH FULLSCAN;
        """)
        after = self.sql(snapshot)
        self.assertEqual(after[0], before[0], "The fixture's repair should preserve table data.")
        [_, [index], stats, actions] = self.sql(assess)
        self.assertLess(index["Fragmentation"], 30)
        self.assertTrue(all(row["StatsRows"] == 4000 for row in stats))
        self.assertTrue(all(row["StatsModifications"] == 0 for row in stats))
        self.assertEqual(actions, [],
                         "After the rebuild and fullscan stats refresh, no candidates should remain.")
        for label, actual, original in zip(("table data", "index metadata", "statistics state"),
                                           self.sql(snapshot), after):
            self.assertEqual(actual, original, f"Assessment changed {label} after maintenance.")


if __name__ == "__main__":
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        from github_summary import SummaryRunner

        unittest.main(verbosity=2, testRunner=SummaryRunner)
    else:
        unittest.main(verbosity=2)
