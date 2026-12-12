param([int] $Port, [string] $Password)

BeforeAll {
    . (Join-Path $PSScriptRoot 'SqlTestHelpers.ps1')
    $Root = Split-Path $PSScriptRoot
    $Procedure = Join-Path $Root 'dbo.AssessIndexMaintenance.sql'
    $Assess = "EXEC DBMaintenance.dbo.AssessIndexMaintenance @DBName = N'YourDatabase'"
    $AssessBehavior = $Assess.Replace('YourDatabase', 'BehaviorScenarios')
    $StatsAction = 'REVIEW STATISTICS UPDATE'
    $deadline = [DateTime]::UtcNow.AddSeconds(120)
    while ($true) {
        try { $master = Open-TestConnection 'master'; break }
        catch [System.Data.SqlClient.SqlException] {
            if ([DateTime]::UtcNow -ge $deadline) {
                throw "The disposable SQL Server did not accept a login within 120 seconds. Check the container logs. $($_.Exception.Message)"
            }
            Start-Sleep -Seconds 2
        }
    }
    try {
        Invoke-SqlFile (Join-Path $PSScriptRoot 'setup.sql') -Connection $master
        Invoke-SqlFile (Join-Path $PSScriptRoot 'behavior-scenarios.sql') -Connection $master
    }
    finally { $master.Dispose() }
    $admin = Open-TestConnection
    try { Invoke-SqlFile $Procedure -Connection $admin }
    finally { $admin.Dispose() }
}

Describe 'Examples and collection scope' {
    BeforeEach { $Session = Open-TestConnection }
    AfterEach { if ($Session) { $Session.Dispose() } }

    It 'Runs the standalone README examples by section' {
        $modes = @{
            'Getting started' = 'default'
            'Just show me what needs attention' = 'candidates'
            'Assess a specific table or index' = 'table'
            'Skip physical inspection' = 'metadata'
            'Assess a readable Availability Group secondary' = 'ag'
        }
        $examples = @{}
        $heading = ''
        $readme = Get-Content -LiteralPath (Join-Path $Root 'README.md') -Raw
        $pattern = '(?ms)^#{1,6}[ \t]+(?<heading>[^\r\n]+)\r?$|^```(?<language>[^\r\n]*)\r?\n(?<body>.*?)^```[ \t]*\r?$'
        foreach ($token in [regex]::Matches($readme, $pattern)) {
            if ($token.Groups['heading'].Success) {
                $heading = $token.Groups['heading'].Value.Trim()
            }
            elseif ($token.Groups['language'].Value.Trim() -eq 'sql') {
                $examples.ContainsKey($heading) | Should -BeFalse -Because "README section '$heading' needs a separate expectation per SQL example"
                $examples[$heading] = $token.Groups['body'].Value
            }
        }
        Assert-SameRows $examples.Keys $modes.Keys 'Map every README SQL example to an expected result or an explicit skip.'
        foreach ($heading in $examples.Keys) {
            $mode = $modes[$heading]
            if ($mode -eq 'ag') {
                $examples[$heading] | Should -Match '@AllowReadableSecondary\s*=\s*1'
                continue
            }
            try {
                $reports = Invoke-TestSql $examples[$heading]
                if ($mode -eq 'candidates') {
                    $reports.Count | Should -Be 1 -Because 'mode 2 returns just the review candidates'
                    Assert-StaleOrdersStatistics $reports[0]
                    continue
                }

                $reports.Count | Should -Be 4 -Because 'mode 0 returns coverage, indexes, statistics, and candidates'
                $reports[0].Count | Should -Be 1 -Because 'coverage is a single report row'
                $reports[1].Count | Should -Be 1 -Because 'only PK_Orders clears the default page minimum'
                $coverage = $reports[0][0]
                $index = $reports[1][0]
                $coverage.DatabaseName | Should -Be 'YourDatabase'
                $coverage.ReplicaRole | Should -Be 'NOT IN AG'
                $coverage.MinLeafPages | Should -Be 1000
                $coverage.EligiblePartitions | Should -Be 1
                $coverage.SelectedPartitions | Should -Be 1
                $index.IndexName | Should -Be 'PK_Orders'
                $index.MetadataRows | Should -Be 2400
                $index.MetadataLeafPages | Should -BeGreaterOrEqual 1000
                Assert-StaleOrdersStatistics $reports[3]
                $scope = @($reports[2] | ForEach-Object { "$($_.SchemaName).$($_.TableName)" } | Sort-Object -Unique)
                if ($mode -eq 'table') {
                    $coverage.MaxPartitions | Should -Be 10
                    Assert-SameRows $scope @('dbo.Orders') 'The table-scoped example should only report dbo.Orders statistics.'
                }
                else {
                    $coverage.MaxPartitions | Should -Be 100
                    Assert-SameRows $scope @('dbo.Orders', 'dbo.OrderNotes', 'archive.Orders') 'Statistics include tables beyond the physical page limit.'
                }
                if ($mode -eq 'metadata') {
                    $coverage.MeasuredPartitions | Should -Be 0
                    foreach ($column in 'MissingMeasurements', 'PhysicalFinishedUTC') {
                        ($null -eq $coverage.$column) | Should -BeTrue -Because "metadata-only coverage leaves $column NULL"
                    }
                    $index.PhysicalStatsStatus | Should -Be 'NOT REQUESTED'
                    foreach ($column in 'LeafPages', 'Density', 'Fragmentation', 'PotentialLeafPages', 'ReservePotentialLeafPages') {
                        ($null -eq $index.$column) | Should -BeTrue -Because "metadata-only output leaves $column NULL"
                    }
                    Assert-SameRows ($reports[3].Action | Sort-Object -Unique) @($StatsAction) 'Metadata-only assessment can still recommend statistics updates.'
                }
                else {
                    $coverage.ScanModeRequested | Should -Be 'SAMPLED'
                    $coverage.MeasuredPartitions | Should -Be 1
                    $coverage.MissingMeasurements | Should -Be 0
                    $index.PhysicalStatsStatus | Should -Be 'COLLECTED'
                    $index.Density | Should -BeGreaterThan 0
                    $index.Density | Should -BeLessOrEqual 100
                }
            }
            catch { throw "README.md section '$heading' failed.`n$($_.Exception.Message)" }
        }
    }

    It 'Runs the readable secondary README example (requires an AG replica)' -Skip {}

    It 'Reports zero coverage for a scope with no matches' {
        $reports = Invoke-TestSql "$Assess, @SchemaName = N'missing';"
        $reports.Count | Should -Be 4
        $reports[0].Count | Should -Be 1
        foreach ($field in 'InventoryPartitions', 'EligiblePartitions', 'SelectedPartitions',
            'MeasuredPartitions', 'MissingMeasurements') {
            $reports[0][0].$field | Should -Be 0 -Because "empty scope produces zero $field"
        }
        foreach ($report in 1..3) {
            $reports[$report].Count | Should -Be 0 -Because 'an unmatched schema leaves every detail report empty'
        }
    }

    It 'Applies metadata limits without restricting statistics to an index' {
        $scope = "$Assess, @MinLeafPages = 1, @IncludePhysicalStats = 0"
        $unlimited = Invoke-TestSql "$scope, @MaxPartitions = NULL;"
        ($null -eq $unlimited[0][0].MaxPartitions) | Should -BeTrue
        $unlimited[0][0].SelectedPartitions | Should -Be 3
        Assert-SameRows $unlimited[1].IndexName @('PK_Orders', 'IX_Orders_StatusCode', 'PK_ArchiveOrders') 'The uncapped scope includes all three rowstore indexes.'
        $limited = Invoke-TestSql "$scope, @MaxPartitions = 1;"
        $limited[0][0].EligiblePartitions | Should -Be 3
        $limited[0][0].SelectedPartitions | Should -Be 1
        Assert-SameRows $limited[1].IndexName @('PK_Orders') 'A cap of one selects the largest eligible partition.'
        $filtered = Invoke-TestSql "$scope, @IndexName = N'IX_Orders_StatusCode';"
        $filtered[0][0].InventoryPartitions | Should -Be 1
        Assert-SameRows $filtered[1].IndexName @('IX_Orders_StatusCode') 'An index-name filter keeps just the matching index.'
        $fields = 'SchemaName', 'TableName', 'StatsName', 'LeadingColumn'
        Assert-SameRows ($filtered[2] | Select-Object $fields) ($unlimited[2] | Select-Object $fields) 'An index-name filter must preserve statistics scope.'
    }

    It 'Caps selection at the largest partition of an index' {
        $scope = "$AssessBehavior, @TableName = N'PartitionedOrders', @MinLeafPages = 1, @IncludePhysicalStats = 0"
        $unlimited = Invoke-TestSql "$scope, @MaxPartitions = NULL;"
        Assert-SameRows $unlimited[1].partition_number @(1, 2) 'The fixture has two nonempty partitions of one index.'
        ($unlimited[1].IndexName | Sort-Object -Unique) | Should -Be 'PK_PartitionedOrders'
        $large = $unlimited[1] | Where-Object partition_number -eq 2
        $small = $unlimited[1] | Where-Object partition_number -eq 1
        $large.MetadataLeafPages | Should -BeGreaterThan $small.MetadataLeafPages -Because 'partition 2 must be larger in the fixture'
        $limited = Invoke-TestSql "$scope, @MaxPartitions = 1;"
        $limited[0][0].EligiblePartitions | Should -Be 2
        Assert-SameRows $limited[1].partition_number @(2) 'A cap of one selects partition 2 by metadata leaf pages.'
    }

    It 'Preserves scope and output across 192 parameter combinations' {
        $scopes = @(
            @{ Filter = ''; Indexes = @('PK_Orders', 'IX_Orders_StatusCode', 'PK_ArchiveOrders'); Tables = @('dbo.Orders', 'dbo.OrderNotes', 'archive.Orders') }
            @{ Filter = ", @SchemaName = N'archive'"; Indexes = @('PK_ArchiveOrders'); Tables = @('archive.Orders') }
            @{ Filter = ", @SchemaName = N'dbo', @TableName = N'Orders', @IndexName = N'IX_Orders_StatusCode'"; Indexes = @('IX_Orders_StatusCode'); Tables = @('dbo.Orders') }
            @{ Filter = ", @TableName = N'missing'"; Indexes = @(); Tables = @() }
        )
        # Expand the independent parameter axes while keeping one named test in CI.
        $axes = [ordered]@{
            Mode = @(0, 1, 2)
            Physical = @(0, 1)
            Scan = @('SAMPLED', 'DETAILED')
            Minimum = @(1, 1000)
            Limit = @('NULL', '1')
            Scope = $scopes
        }
        $cases = @(@{})
        foreach ($axis in $axes.GetEnumerator()) {
            $cases = @(foreach ($existing in $cases) {
                foreach ($value in $axis.Value) {
                    $case = $existing.Clone()
                    $case[$axis.Key] = $value
                    $case
                }
            })
        }
        $cases.Count | Should -Be 192
        New-ActionOutput
        foreach ($case in $cases) {
            $mode, $physical, $scan = $case.Mode, $case.Physical, $case.Scan
            $minimum, $limit, $scope = $case.Minimum, $case.Limit, $case.Scope
            $options = ", @OutputMode = $mode, @IncludePhysicalStats = $physical, @ScanMode = '$scan', @MinLeafPages = $minimum, @MaxPartitions = $limit$($scope.Filter)"
            try {
                $eligible = @($scope.Indexes | Where-Object { $minimum -eq 1 -or $_ -eq 'PK_Orders' })
                $selected = @(if ($limit -eq 'NULL') { $eligible } else { $eligible | Select-Object -First 1 })
                $reports = Invoke-TestSql "$Assess$options;"
                switch ($mode) {
                    0 {
                        $reports.Count | Should -Be 4
                        $coverage = $reports[0][0]
                        $coverage.InventoryPartitions | Should -Be $scope.Indexes.Count
                        $coverage.EligiblePartitions | Should -Be $eligible.Count
                        $coverage.SelectedPartitions | Should -Be $selected.Count
                        $coverage.MeasuredPartitions | Should -Be ($physical * $selected.Count)
                        if ($physical) {
                            $coverage.ScanModeRequested | Should -Be $scan
                            $status = 'COLLECTED'
                        }
                        else {
                            ($null -eq $coverage.ScanModeRequested) | Should -BeTrue
                            $status = 'NOT REQUESTED'
                        }
                        Assert-SameRows $reports[1].IndexName $selected 'Index rows must match the selected fixture partitions.'
                        $tables = @($reports[2] | ForEach-Object { "$($_.SchemaName).$($_.TableName)" } | Sort-Object -Unique)
                        Assert-SameRows $tables $scope.Tables 'Statistics scope is independent of the index-name filter and partition cap.'
                        foreach ($index in $reports[1]) { $index.PhysicalStatsStatus | Should -Be $status }
                        $actions = $reports[3]
                    }
                    1 {
                        $reports.Count | Should -Be 0 -Because 'mode 1 appends without returning reports'
                        $actions = (Invoke-TestSql 'SELECT * FROM #AIMActionOutput; DELETE #AIMActionOutput;')[0]
                    }
                    2 {
                        $reports.Count | Should -Be 1 -Because 'mode 2 returns just candidates'
                        $actions = $reports[0]
                    }
                }
                if ('dbo.Orders' -in $scope.Tables) { Assert-StaleOrdersStatistics $actions }
                else { $actions.Count | Should -Be 0 -Because 'this scope has no review candidates' }
                foreach ($action in $actions | Where-Object ObjectType -eq 'INDEX') {
                    $physical | Should -Be 1
                    $selected | Should -Contain $action.ObjectName
                }
            }
            catch { throw "Matrix combination failed: $options`n$($_.Exception.Message)" }
        }
    }
}

Describe 'Estimates and maintenance outcomes' {
    BeforeEach { $Session = Open-TestConnection }
    AfterEach { if ($Session) { $Session.Dispose() } }

    It 'Calculates density savings and clamps an already dense index' {
        $reports = Invoke-TestSql "$Assess, @ScanMode = 'DETAILED';"
        $index = $reports[1][0]
        $measurement = (Invoke-TestSql @'
            USE YourDatabase;
            SELECT page_count, CONVERT(decimal(12,8), avg_page_space_used_in_percent) AS density
            FROM sys.dm_db_index_physical_stats(DB_ID(), OBJECT_ID(N'dbo.Orders'), 1, 1, 'DETAILED')
            WHERE index_level = 0 AND alloc_unit_type_desc = 'IN_ROW_DATA';
'@)[0][0]
        $reports[0][0].ScanModeRequested | Should -Be 'DETAILED'
        $index.LeafPages | Should -Be $measurement.page_count
        $index.TargetDensity | Should -Be 95
        $index.ReserveTargetDensity | Should -Be 80
        $targets = @{ TargetDensity = 'PotentialLeafPages'; ReserveTargetDensity = 'ReservePotentialLeafPages' }
        foreach ($target in $targets.Keys) {
            $field = $targets[$target]
            $pages = $measurement.page_count
            $expected = [Math]::Max(0, $pages - [Math]::Ceiling($pages * $measurement.density / $index.$target))
            $expected | Should -BeGreaterThan 0 -Because 'the fixture should have room for both packing estimates'
            $index.$field | Should -Be $expected -Because "$field uses $target and rounds required pages up"
        }
        $additional = $index.PotentialLeafPages - $index.ReservePotentialLeafPages
        $additional | Should -BeGreaterThan 0
        $index.AdditionalPotentialMiB | Should -Be ([Math]::Round(([decimal] $additional / 128), 2, 'AwayFromZero'))
        $clamped = (Invoke-TestSql "$Assess, @TargetDensity = 1;")[1][0]
        $clamped.PotentialLeafPages | Should -Be 0
        $clamped.ReservePotentialLeafPages | Should -Be 0
    }

    It 'Reports distinct savings for density review and fill-factor review' {
        $reports = Invoke-TestSql "$AssessBehavior, @TableName = N'SparsePages', @ScanMode = 'DETAILED';"
        $reports[1].Count | Should -Be 1 -Because 'SparsePages has one clustered index'
        $index = $reports[1][0]
        $index.EffectiveFillFactor | Should -Be 20 -Because 'behavior-scenarios.sql sets the nominal fill factor'
        ($index.Fragmentation -ge 30 -and $index.range_scan_count -gt 0) | Should -BeFalse -Because 'SparsePages must qualify through density alone'
        $reserve = $index.ReservePotentialLeafPages
        $extra = $index.PotentialLeafPages - $reserve
        $expected = @{
            'REVIEW INDEX MAINTENANCE' = @{ Pages = $reserve; MiB = $index.ReservePotentialLeafMiB }
            'REVIEW FILL FACTOR' = @{ Pages = $extra; MiB = $index.AdditionalPotentialMiB }
        }
        foreach ($action in $expected.Keys) {
            $expected[$action].Pages | Should -BeGreaterOrEqual (128 * 128) -Because "SparsePages must clear the actual 128 MiB threshold for $action"
        }
        Assert-SameRows $reports[3].Action $expected.Keys 'One action should be returned for each density rule.'
        foreach ($row in $reports[3]) {
            $row.ObjectName | Should -Be 'PK_SparsePages'
            $row.ObjectType | Should -Be 'INDEX'
            $savings = $expected[$row.Action]
            $row.PotentialMiB | Should -Be $savings.MiB -Because "$($row.Action) should report its own kind of savings"
            $percentage = [Math]::Round((100d * $savings.Pages / $index.LeafPages), 2, 'AwayFromZero')
            $row.PotentialReductionPct | Should -Be $percentage -Because 'both percentages use measured leaf pages'
        }
    }

    It 'Applies the statistics thresholds at both sides of each boundary' {
        $cases = @(
            ,@('StatsBoundaries', 'BelowCount', 999, 9.99d, 0)
            ,@('StatsBoundaries', 'AtCount', 1000, 10.00d, 1)
            ,@('StatsPercent', 'BelowPercent', 1248, 4.99d, 0)
            ,@('StatsPercent', 'AtPercent', 1250, 5.00d, 1)
            ,@('StatsOverride', 'BelowOverride', 99999, 4.76d, 0)
            ,@('StatsOverride', 'AtOverride', 100000, 4.76d, 1)
        )
        $reports = Invoke-TestSql "$AssessBehavior, @IncludePhysicalStats = 0;"
        foreach ($case in $cases) {
            $table, $name, $count, $percentage, $expected = $case
            $matchingStats = @($reports[2] | Where-Object { $_.TableName -eq $table -and $_.StatsName -eq $name })
            $matchingStats.Count | Should -Be 1 -Because "behavior-scenarios.sql creates $table.$name"
            $matchingStats[0].StatsModifications | Should -Be $count -Because "the $table.$name fixture must change its leading column $count times"
            $matchingStats[0].StatsModificationPct | Should -Be $percentage -Because "the $table.$name fixture must reach the intended percentage"
            $candidates = @($reports[3] | Where-Object { $_.TableName -eq $table -and $_.ObjectName -eq $name -and $_.Action -eq $StatsAction })
            $candidates.Count | Should -Be $expected -Because "$table.$name has $count modifications at $percentage%. Check the README screening criteria"
        }
    }

    It 'Recommends maintenance before repair and preserves both target states' {
        Invoke-SqlFile (Join-Path $PSScriptRoot 'maintenance-scenario.sql')
        $assessScenario = "EXEC DBMaintenance.dbo.AssessIndexMaintenance @DBName = N'MaintenanceScenario', @MinLeafPages = 1, @ScanMode = 'DETAILED'"
        $snapshot = @'
            SELECT COUNT_BIG(*) AS rows, CHECKSUM_AGG(BINARY_CHECKSUM(*)) AS data_checksum
            FROM dbo.Orders WITH (INDEX(PK_ScenarioOrders));

            SELECT i.name, i.fill_factor, i.is_disabled, p.hobt_id, p.partition_id, d.in_row_data_page_count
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
'@
        $before = Invoke-TestSql $snapshot
        $reports = Invoke-TestSql $assessScenario
        $reports[1][0].Fragmentation | Should -BeGreaterOrEqual 30 -Because 'the unhealthy fixture must cross the fragmentation threshold'
        $reports[1][0].range_scan_count | Should -BeGreaterThan 0 -Because 'the snapshot scan should register activity'
        $stale = $reports[2] | Where-Object StatsName -eq 'Scenario_Status'
        $stale.StatsRows | Should -Be 2000
        $stale.StatsModifications | Should -Be 2000
        $keys = $reports[3] | ForEach-Object { "$($_.ObjectName)/$($_.Action)" }
        Assert-SameRows $keys @(
            'PK_ScenarioOrders/REVIEW INDEX MAINTENANCE'
            "PK_ScenarioOrders/$StatsAction"
            "Scenario_Status/$StatsAction"
        ) 'Before maintenance, expect one fragmentation candidate and two stale statistics.'

        # Compare recommendations and savings across output modes without pinning live DMV counters.
        $fields = 'SchemaName', 'TableName', 'ObjectName', 'ObjectType', 'partition_number',
            'Action', 'PotentialMiB', 'PotentialReductionPct'
        $expected = $reports[3] | Select-Object $fields
        New-ActionOutput
        foreach ($mode in 1, 2) {
            $output = Invoke-TestSql "$assessScenario, @OutputMode = $mode;"
            if ($mode -eq 1) {
                $output.Count | Should -Be 0 -Because 'append mode emits no result sets'
                $output = Invoke-TestSql 'SELECT * FROM #AIMActionOutput;'
            }
            $output.Count | Should -Be 1
            Assert-SameRows ($output[0] | Select-Object $fields) $expected "Mode $mode should deliver the same candidates as mode 0."
        }
        $observed = Invoke-TestSql $snapshot
        $labels = 'table data', 'index metadata', 'statistics state'
        foreach ($report in 0..2) {
            Assert-SameRows $observed[$report] $before[$report] "Assessment changed $($labels[$report]) before maintenance."
        }

        # The test acts as the DBA between assessments.
        $null = Invoke-TestSql @'
            ALTER INDEX PK_ScenarioOrders ON dbo.Orders REBUILD;
            UPDATE STATISTICS dbo.Orders WITH FULLSCAN;
'@
        $after = Invoke-TestSql $snapshot
        Assert-SameRows $after[0] $before[0] 'The repair must preserve table data.'
        $reports = Invoke-TestSql $assessScenario
        $reports[1][0].Fragmentation | Should -BeLessThan 30
        foreach ($statistic in $reports[2]) {
            $statistic.StatsRows | Should -Be 4000
            $statistic.StatsModifications | Should -Be 0
        }
        $reports[3].Count | Should -Be 0 -Because 'the rebuild and statistics refresh should clear the recommendations'
        $observed = Invoke-TestSql $snapshot
        foreach ($report in 0..2) {
            Assert-SameRows $observed[$report] $after[$report] "Assessment changed $($labels[$report]) after maintenance."
        }
    }
}

Describe 'Deployment, output, and guardrails' {
    BeforeEach { $Session = Open-TestConnection }
    AfterEach { if ($Session) { $Session.Dispose() } }

    It 'Redeploys on the same procedure object' {
        $metadata = @'
            SELECT object_id, OBJECT_DEFINITION(object_id) AS definition
            FROM sys.procedures WHERE object_id = OBJECT_ID(N'dbo.AssessIndexMaintenance');
'@
        $original = (Invoke-TestSql $metadata)[0]
        try {
            $null = Invoke-TestSql 'ALTER PROCEDURE dbo.AssessIndexMaintenance AS SELECT -1 AS Stub;'
            Invoke-SqlFile $Procedure
            Assert-SameRows ((Invoke-TestSql $metadata)[0]) $original 'Redeployment should restore the definition on the same object.'
            Assert-StaleOrdersStatistics ((Invoke-TestSql "$Assess, @OutputMode = 2;")[0])
        }
        finally { Invoke-SqlFile $Procedure }
    }

    It 'Appends candidates twice and preserves the caller row' {
        New-ActionOutput
        $null = Invoke-TestSql @'
            INSERT #AIMActionOutput (DatabaseName, SchemaName, TableName, ObjectName)
            VALUES (N'YourDatabase', N'dbo', N'Orders', N'caller sentinel');
'@
        $options = "$Assess, @IncludePhysicalStats = 0, @OutputMode = "
        $expected = (Invoke-TestSql ($options + '2;'))[0]
        Assert-StaleOrdersStatistics $expected
        foreach ($call in 1..2) {
            (Invoke-TestSql ($options + '1;')).Count | Should -Be 0 -Because "append call $call should emit no result sets"
        }
        $rows = (Invoke-TestSql 'SELECT * FROM #AIMActionOutput;')[0]
        @($rows | Where-Object ObjectName -eq 'caller sentinel').Count | Should -Be 1
        Assert-SameRows ($rows | Where-Object ObjectName -ne 'caller sentinel') ($expected + $expected) 'Two calls should append two copies of the candidates.'
    }

    It 'Rejects invalid arguments and transaction modes with documented errors' {
        $cases = @(
            ,@("$Assess, @MinLeafPages = 0;", 50202)
            ,@("$Assess, @MinLeafPages = NULL;", 50202)
            ,@("$Assess, @MaxPartitions = 0;", 50202)
            ,@("$Assess, @TargetDensity = 101;", 50202)
            ,@("$Assess, @TargetDensity = 0;", 50202)
            ,@("$Assess, @TargetDensity = NULL;", 50202)
            ,@("$Assess, @ScanMode = 'LIMITED';", 50202)
            ,@("$Assess, @ScanMode = NULL;", 50202)
            ,@("$Assess, @OutputMode = 3;", 50202)
            ,@("$Assess, @OutputMode = NULL;", 50202)
            ,@("$Assess, @IncludePhysicalStats = NULL;", 50202)
            ,@("$Assess, @AllowReadableSecondary = NULL;", 50202)
            ,@("$Assess, @OutputMode = 1;", 50206)
            ,@($Assess.Replace('YourDatabase', 'master'), 50204)
            ,@($Assess.Replace('YourDatabase', 'MissingDatabase'), 50204)
            ,@("SET IMPLICIT_TRANSACTIONS ON; $Assess", 50200)
            ,@("BEGIN TRANSACTION; $Assess", 50200)
        )
        foreach ($case in $cases) {
            # Isolate transaction settings and errors from every other call.
            $connection = Open-TestConnection
            try { Assert-SqlError $case[0] $case[1] -Connection $connection }
            finally { $connection.Dispose() }
        }
    }

    It 'Preserves a caller temp table when its name collides' {
        $null = Invoke-TestSql @'
            CREATE TABLE #AIMPhysical (
                object_id int, index_id int NULL, partition_number int NULL, LeafPages bigint NULL,
                Density float NULL, Fragmentation float NULL, AvgFragmentPages float NULL,
                Depth int NULL, GhostRecords bigint NULL, InspectedUTC datetime2(7) NULL
            );
            INSERT #AIMPhysical (object_id) VALUES (42);
'@
        Assert-SqlError $Assess 50203
        Assert-SameRows ((Invoke-TestSql 'SELECT object_id FROM #AIMPhysical;')[0].object_id) @(42) 'The caller table and its row must remain intact.'
    }

    It 'Assesses a standalone read-only database' {
        $null = Invoke-TestSql 'ALTER DATABASE YourDatabase SET READ_ONLY;'
        try {
            $reports = Invoke-TestSql $Assess
            $reports[0][0].DatabaseUpdateability | Should -Be 'READ_ONLY'
            $reports[1][0].PhysicalStatsStatus | Should -Be 'COLLECTED'
            Assert-StaleOrdersStatistics $reports[3]
        }
        finally { $null = Invoke-TestSql 'ALTER DATABASE YourDatabase SET READ_WRITE;' }
    }

    It 'Keeps standalone results when the secondary opt-in is set' {
        foreach ($physical in 0..1) {
            $scope = "$Assess, @IncludePhysicalStats = $physical"
            $baseline = Invoke-TestSql $scope
            $optedIn = Invoke-TestSql "$scope, @AllowReadableSecondary = 1;"
            $optedIn[0][0].ReplicaRole | Should -Be 'NOT IN AG'
            $optedIn[0][0].MeasuredPartitions | Should -Be $baseline[0][0].MeasuredPartitions
            $fields = 'TableName', 'ObjectName', 'ObjectType', 'Action', 'PotentialMiB', 'PotentialReductionPct'
            Assert-SameRows ($optedIn[3] | Select-Object $fields) ($baseline[3] | Select-Object $fields) "Secondary opt-in must not change standalone candidates with physical inspection $physical."
        }
    }
}
