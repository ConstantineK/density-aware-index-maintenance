function Open-TestConnection {
    param([string] $Database = 'DBMaintenance')

    $builder = [System.Data.SqlClient.SqlConnectionStringBuilder]::new()
    $builder['Data Source'] = "127.0.0.1,$Port"
    $builder['Initial Catalog'] = $Database
    $builder['User ID'] = 'sa'
    $builder['Password'] = $Password
    $builder['Connect Timeout'] = 3
    $builder['Encrypt'] = $true
    # The disposable loopback container uses a self-signed certificate.
    $builder['TrustServerCertificate'] = $true
    $builder['Pooling'] = $false
    $connection = [System.Data.SqlClient.SqlConnection]::new($builder.ConnectionString)
    try {
        $connection.Open()
        return $connection
    }
    catch {
        $connection.Dispose()
        throw
    }
}

function Invoke-TestSql {
    param([string] $Sql, $Connection = $Session)

    $command = $Connection.CreateCommand()
    $command.CommandText = $Sql
    $command.CommandTimeout = 60
    $sets = [Collections.Generic.List[object]]::new()
    try {
        $reader = $command.ExecuteReader()
        try {
            do {
                if ($reader.FieldCount -eq 0) { continue }
                $rows = [Collections.Generic.List[object]]::new()
                while ($reader.Read()) {
                    $row = [ordered]@{}
                    for ($column = 0; $column -lt $reader.FieldCount; $column++) {
                        $row[$reader.GetName($column)] = if (!$reader.IsDBNull($column)) {
                            $reader.GetValue($column)
                        }
                    }
                    $rows.Add([pscustomobject] $row)
                }
                $sets.Add($rows.ToArray())
            } while ($reader.NextResult())
        }
        finally { $reader.Dispose() }
        return ,$sets.ToArray()
    }
    catch {
        throw [InvalidOperationException]::new(
            "SQL Server rejected the test batch. Submitted SQL:`n$Sql`n$($_.Exception.Message)",
            $_.Exception
        )
    }
    finally { $command.Dispose() }
}

function Invoke-SqlFile {
    param([string] $Path, $Connection = $Session)

    $batches = (Get-Content -LiteralPath $Path -Raw) -split '(?im)^GO[ \t]*\r?$'
    for ($index = 0; $index -lt $batches.Count; $index++) {
        if ([string]::IsNullOrWhiteSpace($batches[$index])) { continue }
        try { $null = Invoke-TestSql $batches[$index] -Connection $Connection }
        catch {
            throw [InvalidOperationException]::new(
                "SQL file '$Path', batch $($index + 1) failed.`n$($_.Exception.Message)",
                $_.Exception
            )
        }
    }
}

function Assert-SqlError {
    param([string] $Sql, [int] $Number, $Connection = $Session)

    try { $null = Invoke-TestSql $Sql -Connection $Connection }
    catch {
        $cause = $_.Exception
        while ($cause -and $cause -isnot [System.Data.SqlClient.SqlException]) {
            $cause = $cause.InnerException
        }
        if (!$cause -or $cause.Number -ne $Number) {
            throw "Expected SQL error $Number for this rejected call.`n$($_.Exception.Message)"
        }
        return
    }
    throw "Expected SQL error $Number, but SQL Server accepted this call:`n$Sql"
}

function Assert-SameRows {
    param($Actual, $Expected, [string] $Because)

    # Compare as multisets. Report order is covered separately where it is part of the contract.
    $actualRows = @($Actual | Where-Object { $null -ne $_ } | ForEach-Object { ConvertTo-Json -InputObject $_ -Compress -Depth 6 } | Sort-Object)
    $expectedRows = @($Expected | Where-Object { $null -ne $_ } | ForEach-Object { ConvertTo-Json -InputObject $_ -Compress -Depth 6 } | Sort-Object)
    if (Compare-Object -ReferenceObject $expectedRows -DifferenceObject $actualRows -CaseSensitive) {
        $expectedText = $expectedRows -join "`n"
        $actualText = $actualRows -join "`n"
        throw "$Because`nExpected rows:`n$expectedText`nActual rows:`n$actualText"
    }
}

function New-ActionOutput {
    $null = Invoke-TestSql @'
        CREATE TABLE #AIMActionOutput (
            ServerName nvarchar(128) NULL, DatabaseName sysname, SchemaName sysname,
            TableName sysname, ObjectName sysname, ObjectType varchar(10) NULL,
            partition_number int NULL, [Action] varchar(24) NULL, Reason varchar(40) NULL,
            [FillFactor] tinyint NULL, Density decimal(6,2) NULL, Fragmentation decimal(6,2) NULL,
            PotentialMiB decimal(19,2) NULL, PotentialReductionPct decimal(6,2) NULL,
            UsageRowPresent bit NULL, range_scan_count bigint NULL, StatsModifications bigint NULL,
            StatsModificationPct decimal(28,2) NULL, StatsNoRecompute bit NULL,
            object_id int NULL, IndexOrStatsID int NULL
        );
'@
}

function Assert-StaleOrdersStatistics {
    param($Actions)

    @($Actions | Where-Object TableName -eq 'OrderNotes').Count | Should -Be 0 -Because 'the clean heap statistics should not need maintenance'
    $matching = @($Actions | Where-Object ObjectName -eq 'Orders_Status')
    $matching.Count | Should -Be 1 -Because 'setup.sql changes the leading column 1,200 times and should produce one Orders_Status candidate'
    $action = $matching[0]
    $action.Action | Should -Be $StatsAction
    $action.ObjectType | Should -Be 'STATISTICS'
    $action.StatsModifications | Should -Be 1200
    $action.StatsModificationPct | Should -Be 50
    foreach ($column in 'PotentialMiB', 'PotentialReductionPct', 'partition_number') {
        ($null -eq $action.$column) | Should -BeTrue -Because "statistics candidates should leave $column NULL"
    }
}
