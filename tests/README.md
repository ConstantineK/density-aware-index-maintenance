# SQL Server integration tests

Use this suite to see what the assessment reports against a real SQL Server before you send a change for review. GitHub Actions runs the same command on Ubuntu.

## Run locally

- Use x86-64 Linux with Docker or Podman and PowerShell 7.4 or later.
- From the repository root, run `pwsh -NoProfile -File tests/Run-Tests.ps1`.
- For Podman, add `-Runtime podman`.
- To rerun one case, add a test name pattern such as `-TestName '*statistics thresholds*'`.
- The runner uses Pester 5.7.1. If that version is absent, it downloads it from PowerShell Gallery into a temporary directory.
- On a first run, the container engine may report that the pinned SQL Server image is missing locally and then download it. The tests wait for SQL Server to accept a login.

## Follow a test run

```mermaid
flowchart TD
    A["Run Run-Tests.ps1 locally or in GitHub Actions"]
    B["Load pinned Pester and the SQL client bundled with PowerShell"]
    C["Start SQL Server 2025 on a random loopback port"]
    D["Create the administrative and fixture databases, then install the procedure"]
    E["Run README examples, parameter matrix, and regression tests"]
    F{"Did the run fail?"}
    G["Print recent SQL Server logs if a container started"]
    H["Remove the container and temporary module files"]
    A --> B --> C --> D --> E --> F
    F -->|Yes| G --> H
    F -->|No| H
```

- [Run-Tests.ps1](Run-Tests.ps1) starts and cleans up the disposable server, runs Pester, and writes the Actions summary.
- [setup.sql](setup.sql) creates an administrative database for the procedure and a separate target database with test tables, indexes, and statistics.
- [behavior-scenarios.sql](behavior-scenarios.sql) creates a separate database for screening thresholds and partition selection. The sparse index uses about 320 MiB of leaf pages so both savings rules can reach their actual 128 MiB thresholds.
- [Assessment.Tests.ps1](Assessment.Tests.ps1) names each Pester scenario. [SqlTestHelpers.ps1](SqlTestHelpers.ps1) manages SQL sessions and reads every result set, including empty reports.

## Test catalog

### Examples and collection scope

- **Runs the standalone README examples by section** checks the default, candidates-only, table-scoped, and metadata-only examples against fixture data. A new example needs an expectation or an explicit skip.
- **Runs the readable secondary README example (requires an AG replica)** appears as a skipped test in the Actions summary. The standalone README test still verifies that its SQL opts in to physical inspection.
- **Preserves scope and output across 192 parameter combinations** crosses output mode, physical inspection, scan mode, minimum leaf pages, partition cap, and filter scope.
- **Applies metadata limits without restricting statistics to an index** checks that an index-name filter leaves statistics scope intact.
- **Reports zero coverage for a scope with no matches** expects one coverage row with zero counts and three empty reports.
- **Caps selection at the largest partition of an index** checks that both partitions of a single index qualify and a cap of one picks the partition with more leaf pages.

### Estimates and maintenance outcomes

- **Calculates density savings and clamps an already dense index** uses SQL Server's measured page count and density to verify both packing estimates and the zero-savings case.
- **Reports distinct savings for density review and fill-factor review** checks that a sparse index qualifies under both rules and each action reports the right MiB and percentage.
- **Applies the statistics thresholds at both sides of each boundary** checks the 1,000-modification floor, the 5% threshold, and the 100,000-modification override.
- **Recommends maintenance before repair and preserves both target states** compares candidates across all three output modes and checks that the recommendations clear after the test rebuilds the index and refreshes statistics. It compares data, index metadata, and statistics state around each assessment. [Maintenance fixture](maintenance-scenario.sql)

### Deployment, output, and guardrails

- **Redeploys on the same procedure object** installs over a stub, confirms the object ID stays the same, and runs the restored procedure.
- **Appends candidates twice and preserves the caller row** confirms mode 1 appends twice and emits no result sets.
- **Rejects invalid arguments and transaction modes with documented errors** checks SQL Server error numbers for invalid inputs, missing mode 1 output tables, and explicit or implicit transactions.
- **Preserves a caller temp table when its name collides** checks the rejection and confirms that the caller's row survives.
- **Assesses a standalone read-only database** verifies physical inspection and statistics candidates on a read-only target.
- **Keeps standalone results when the secondary opt-in is set** checks that scope and candidates stay the same with physical inspection enabled or disabled.

## When a test fails

- Start with the named test and assertion. Matrix failures name the parameter combination. Threshold failures name the table and statistic, the measured boundary, and the expected decision.
- When a fixture precondition fails, check the referenced fixture SQL and its measurements. When the preconditions pass and the candidate result differs, check the procedure against the README rule.
- A failed SQL batch reports the fixture file and batch number along with the SQL Server error and submitted SQL. If setup fails before a SQL batch runs, check image download, startup, or login output. The runner prints recent SQL Server logs when it has a container to inspect.
- In GitHub Actions, open the workflow run's **Summary** tab for test outcomes, timings, skipped examples, and failure locations. Open **Run SQL Server integration tests** in the job for full diagnostics.

## Availability Groups

- CI skips the readable-secondary example. Testing it requires a primary and secondary, authenticated replication endpoints, and a database joined and readable on the secondary. The standard run starts one disposable server.
- The standalone read-only test covers a read-only target. Checking the AG opt-in guard and REDO behavior requires a readable replica. [Availability groups on Linux](https://learn.microsoft.com/en-us/sql/linux/sql-server-linux-availability-group-overview)
