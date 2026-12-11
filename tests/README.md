# SQL Server integration tests

Use this suite to see what the assessment reports against a real SQL Server before you send a change for review. GitHub Actions runs the same command on Ubuntu.

## Run locally

- Use x86-64 Linux with Docker or Podman and Python 3.12 with `venv`.
- From the repository root, run `bash tests/run.sh`.
- For Podman, run `CONTAINER_RUNTIME=podman bash tests/run.sh`.
- To rerun one case, pass its Python test name. For example, run `bash tests/run.sh AssessmentTests.test_statistics_candidate_thresholds`.
- On a first run, the container engine may report that the pinned SQL Server image is missing locally and then download it. The tests wait for SQL Server to accept a login.

## Follow a test run

```mermaid
flowchart TD
    A["Run bash tests/run.sh locally or in GitHub Actions"]
    B["Create a temporary Python environment and install the SQL Server driver"]
    C["Start SQL Server 2025 on a random loopback port"]
    D["Create the administrative and fixture databases, then install the procedure"]
    E["Run README examples, parameter matrix, and regression tests"]
    F{"Did the run fail?"}
    G["Print recent SQL Server logs if a container started"]
    H["Remove the container and temporary Python environment"]
    A --> B --> C --> D --> E --> F
    F -->|Yes| G --> H
    F -->|No| H
```

- [run.sh](run.sh) handles setup and cleanup. It generates a temporary SQL password and starts a fresh server for the run.
- [setup.sql](setup.sql) creates an administrative database for the procedure and a separate target database with test tables, indexes, and statistics.
- [behavior-scenarios.sql](behavior-scenarios.sql) creates a separate database for screening thresholds and partition selection. The sparse index uses about 320 MiB of leaf pages so both savings rules can reach their actual 128 MiB thresholds.
- [test_assessment.py](test_assessment.py) uses Python's built-in `unittest` and a SQL Server driver to inspect every result set the procedure returns.

## Test catalog

### Examples and collection scope

- `test_readme_examples` reads SQL by section heading from the root README and checks the default, candidates-only, table-scoped, and metadata-only examples against fixture data. A new example needs an expectation or an explicit skip.
- `test_parameter_matrix` covers 192 combinations of output mode, physical inspection, scan mode, minimum leaf pages, partition cap, and filter scope. It checks coverage, which indexes and statistics qualify, and how candidates are delivered.
- `test_metadata_limits_and_index_filter` shows that a one-partition cap keeps the largest eligible partition and that an index-name filter leaves the statistics scope intact.
- `test_empty_scope_reports_zero_coverage` checks that a filter matching nothing returns one coverage row with zero counts and three empty reports.
- `test_partition_cap_selects_largest_partition` verifies that both partitions of one index are eligible and that a one-partition cap picks the partition with more leaf pages.

### Estimates and maintenance outcomes

- `test_density_estimates` calculates both packing estimates from the engine's measured page count and density. It verifies the additional savings and checks that a target below the measured density gives zero savings.
- `test_density_and_fill_factor_actions_use_distinct_savings` checks that a sparse index qualifies under both density rules and that each action reports the right MiB and percentage.
- `test_statistics_candidate_thresholds` checks both sides of the 1,000-modification floor, the 5% threshold, and the 100,000-modification override. Fixture checks confirm that each statistic actually reaches its intended boundary.
- `test_before_and_after_maintenance` uses [maintenance-scenario.sql](maintenance-scenario.sql) to create a fragmented clustered index and stale statistics. It expects both kinds of candidate across all three output modes before the test rebuilds the index and refreshes statistics. It then expects an empty candidate list. It checks that assessment itself preserves table data, index metadata, and statistics state both times.

### Deployment, output, and guardrails

- `test_redeployment_alters_existing_procedure` replaces a stub definition on the existing procedure, checks that its object ID stays the same, and runs the restored procedure.
- `test_output_mode_appends` calls mode 1 twice and checks that both batches reach the caller's temp table, the original row survives, and neither call emits a result set.
- `test_invalid_calls` checks SQL Server error numbers for invalid parameters or database names, missing mode 1 output tables, and explicit or implicit transactions.
- `test_caller_temp_table_is_preserved` checks that the procedure rejects a call when the caller owns a temp table with the same name and columns as an internal table. The caller's row survives.
- `test_standalone_read_only_target` verifies physical inspection and statistics candidates against a read-only standalone database.
- `test_standalone_secondary_opt_in` checks that setting the secondary opt-in flag on a standalone database preserves coverage and candidates with physical inspection enabled or disabled.

## When a test fails

- Start with the named test and assertion. Matrix failures name the parameter combination. Threshold failures name the table and statistic, the measured boundary, and the expected decision.
- When a fixture precondition fails, check the referenced fixture SQL and its measurements. When the preconditions pass and the candidate result differs, check the procedure against the README rule.
- A failed SQL batch reports the fixture file and batch number along with the SQL Server error and submitted SQL. If setup fails before a SQL batch runs, check image download, startup, or login output. The runner prints recent SQL Server logs when it has a container to inspect.
- In GitHub Actions, open the workflow run's **Summary** tab for test outcomes, timings, skipped examples, and failure locations. Open **Run SQL Server integration tests** in the job for full diagnostics.

## Availability Groups

- CI skips the readable-secondary example. Testing it requires a primary and secondary, authenticated replication endpoints, and a database joined and readable on the secondary. The standard run starts one disposable server.
- The standalone read-only test covers a read-only target. Checking the AG opt-in guard and REDO behavior requires a readable replica. [Availability groups on Linux](https://learn.microsoft.com/en-us/sql/linux/sql-server-linux-availability-group-overview)
