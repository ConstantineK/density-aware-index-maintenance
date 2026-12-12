#Requires -Version 7.4
[CmdletBinding()]
param(
    [ValidateSet('docker', 'podman')]
    [string] $Runtime = 'docker',
    [string] $TestName
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true

function Write-TestSummary {
    param($Result)

    if (!$env:GITHUB_STEP_SUMMARY) { return }
    $lines = @(
        '## SQL Server integration tests'
        ''
        "**$($Result.Result)** · $($Result.PassedCount) passed · $($Result.FailedCount) failed · $($Result.SkippedCount) skipped"
        ''
        '| Area | Test | Result | Time |'
        '| --- | --- | --- | ---: |'
    )
    foreach ($test in $Result.Tests | Where-Object Result -ne 'NotRun') {
        $area = $test.Path[0]
        $seconds = $test.Duration.TotalSeconds.ToString('0.00', [Globalization.CultureInfo]::InvariantCulture)
        $lines += "| $area | $($test.ExpandedName) | $($test.Result) | $seconds s |"
    }
    if ($Result.Result -ne 'Passed') {
        $lines += '', 'Open **Run SQL Server integration tests** for assertions, SQL errors, and server logs.'
    }
    Add-Content -LiteralPath $env:GITHUB_STEP_SUMMARY -Value $lines
}

$image = 'mcr.microsoft.com/mssql/server:2025-latest@sha256:8b39805405ae65bd6342cc9e848ee8fe33f7af819b85899654610c368ebfb901'
$pesterVersion = '5.7.1'
$workDir = [IO.Directory]::CreateTempSubdirectory('aim-tests-')
$container = $null
$completed = $false
try {
    if (Get-Module -ListAvailable Pester | Where-Object Version -eq $pesterVersion) {
        Import-Module Pester -RequiredVersion $pesterVersion
    }
    else {
        Write-Host "Saving Pester $pesterVersion in a temporary directory."
        Save-PSResource -Name Pester -Version $pesterVersion -Repository PSGallery -TrustRepository -Path $workDir.FullName
        Import-Module (Join-Path $workDir.FullName "Pester/$pesterVersion/Pester.psd1")
    }
    Add-Type -AssemblyName System.Data.SqlClient

    Write-Host 'Starting the disposable SQL Server container.'
    $password = 'Aim9!' + [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(24))
    $previousPassword = $env:MSSQL_SA_PASSWORD
    $env:MSSQL_SA_PASSWORD = $password
    try {
        $arguments = @('run', '--detach', '--publish', '127.0.0.1::1433', '--env', 'ACCEPT_EULA=Y',
                       '--env', 'MSSQL_PID=Developer', '--env', 'MSSQL_SA_PASSWORD', $image)
        $container = & $Runtime @arguments
    }
    finally {
        $env:MSSQL_SA_PASSWORD = $previousPassword
    }
    $binding = & $Runtime port $container '1433/tcp'
    if ($binding -notmatch '^127\.0\.0\.1:(\d+)$') {
        throw "Expected a loopback binding for SQL Server. Container reported '$binding'."
    }
    $port = [int] $Matches[1]

    $configuration = New-PesterConfiguration
    $configuration.Run.Container = @(
        New-PesterContainer -Path (Join-Path $PSScriptRoot 'Assessment.Tests.ps1') -Data @{
            Port = $port
            Password = $password
        }
    )
    $configuration.Run.PassThru = $true
    $configuration.Output.Verbosity = 'Detailed'
    if ($TestName) { $configuration.Filter.FullName = @($TestName) }
    $result = Invoke-Pester -Configuration $configuration
    if ($result.TotalCount -eq $result.NotRunCount) { throw "No Pester tests ran. Test name filter: '$TestName'." }
    Write-TestSummary $result
    $completed = $result.Result -eq 'Passed'
}
finally {
    if (!$completed -and $env:GITHUB_STEP_SUMMARY -and
        (!(Test-Path -LiteralPath $env:GITHUB_STEP_SUMMARY) -or
            (Get-Item -LiteralPath $env:GITHUB_STEP_SUMMARY).Length -eq 0)) {
        try {
            Add-Content -LiteralPath $env:GITHUB_STEP_SUMMARY -Value @(
                '## SQL Server integration tests'
                ''
                '**Failed before test results were available.** Open **Run SQL Server integration tests** for setup and server logs.'
            )
        }
        catch { Write-Warning "Could not write the Actions setup summary. $($_.Exception.Message)" }
    }
    try {
        if ($container) {
            try {
                if (!$completed) { & $Runtime logs --tail 100 $container }
            }
            finally { & $Runtime rm --force $container | Out-Null }
        }
    }
    finally { Remove-Item -LiteralPath $workDir.FullName -Force -Recurse }
}
if (!$completed) { exit 1 }
