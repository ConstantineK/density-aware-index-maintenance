# Reviewing the SQL Server assessment

`dbo.AssessIndexMaintenance.sql` installs the assessment in a writable administrative database. Exercise the installed procedure on the SQL Server Database Engine against a separate target database in autocommit mode. Use `pwsh -NoProfile -File tests/Run-Tests.ps1` for the same SQL Server 2025 integration run as Ubuntu CI. Use disposable databases and synthetic data for reproductions.

## Procedure review

- Keep execution assessment-only. The installation batch may create or alter the procedure. Calling it may use local temp tables and append to the caller's `#AIMActionOutput` in mode 1. Inspect both the outer procedure and generated SQL for writes to user data or catalogs, index maintenance, statistics updates, cache flushes, and permission changes.
- Verify the target database context, permissions and identifier handling. Quote database identifiers, bind scalar filters as parameters, preserve caller ownership of temp tables, and retain the autocommit and readable-secondary checks. Review DMV and catalog permissions separately when changing how metadata is collected.
- Check that physical reads are limited to the selected in-row leaf partitions and bypassed in metadata-only mode. Statistics keep their independent schema and table scope. Treat missing measurements and counters as NULL, account for counter resets, and remember that index-wide counters and statistics may repeat across partitions. [Physical statistics DMV](https://learn.microsoft.com/en-us/sql/relational-databases/system-dynamic-management-views/sys-dm-db-index-physical-stats-transact-sql) · [Statistics properties DMV](https://learn.microsoft.com/en-us/sql/relational-databases/system-dynamic-management-views/sys-dm-db-stats-properties-transact-sql)
- Check the documented packing arithmetic, fill factor cap, ceiling, zero clamp, units, and candidate thresholds. Review values on both sides of any changed boundary. Verify result-set count, order, column names, types and nullability where callers depend on them.

## Pull requests

Use the [PR template](.github/pull_request_template.md) for every pull request.

- **Why** — Lead with who encounters the problem, what they experience, and what the change helps them do.
- **Impact** — Explain what changes for users, operators, or reviewers. Name the affected behavior and why it matters.
- **Tradeoffs and required changes** — Describe any costs, limitations, rollout steps, or caller updates. Say when no action is required.
- **Before and after** — When relevant, use the same input or scenario to show the problem before the change and the outcome afterward.
- **Verification** — List the checks you ran, their results, and any gaps.

Strongly prefer a small Mermaid diagram or another visual GitHub renders inline. Use it to show the changed flow, behavior, or before-and-after outcome. Put the diagram near the text it supports and label it so reviewers can follow it without knowing the implementation.

## Documentation and regression tests

- Give each test a short name that describes the behavior it protects. Use subtests to identify the options or fixture row at fault. Make failures explain the expected behavior and identify the SQL or fixture to check. Distinguish a fixture that missed its preconditions from a procedure that returned the wrong outcome.
- Update the [test catalog](tests/README.md#test-catalog) when adding, renaming, or removing a test. Group related tests if the list grows, and explain individual cases where the setup or assertion protects a distinct concern.

- Review every example and use case in the root README and any added documentation. Run executable examples directly from the docs against staged data and assert their results. Verify worked calculations and prose-described variants against the shipped behavior. Update tests and docs alongside a changed contract. Document any scenario that requires infrastructure outside standalone CI.
- Extend the parameter matrix when a choice changes filtering, physical collection, candidate selection or output shape. Prefer a full cross-product of interacting choices and targeted tests for independent boundaries. Exercise default, explicit, NULL and invalid values where applicable, including empty scopes and combinations that exclude all index partitions but still report statistics.
- Keep a deliberately unhealthy fixture with known candidate rows and a repaired state with known post-maintenance output. Apply repairs in the test setup between assessments. Verify that each assessment preserves data, index and statistics state. Use observed measurements or stable properties where the engine can legitimately vary layout, timestamps or counters.
- Run the suite before submitting a change. Keep the standalone read-only case and the explicit readable-secondary skip. Validate changes to replica handling on a real readable secondary before claiming coverage for that behavior. [Availability groups on Linux](https://learn.microsoft.com/en-us/sql/linux/sql-server-linux-availability-group-overview)
