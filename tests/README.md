# SQL Server integration tests

From the repository root, run `bash tests/run.sh` on x86-64 Linux with Docker and Python 3.12 including `venv`. With Podman, run `CONTAINER_RUNTIME=podman bash tests/run.sh`. GitHub Actions runs the same command on Ubuntu.

The runner starts a disposable SQL Server 2025 Developer container with a generated password and a randomly assigned loopback port. It waits for a SQL login, runs `setup.sql` to create the administrative and target databases, and installs the checked-in procedure. The runner removes the container on exit and prints the server log if a test fails.

Python's standard `unittest` and one SQL Server driver let the tests inspect all result sets from a call. The suite reads the SQL examples directly from the root README. It checks collection coverage, index and statistics scope, estimated page savings, candidate-only output, and the metadata-only path. Separate cases exercise redeployment over an existing procedure, append mode, input and transaction guards, caller temp tables, and a standalone read-only database. Assertions use fixture facts and the engine's observed page density, so CI can tolerate changes in physical layout and live counters.

The parameter matrix crosses all three output modes with both physical-inspection settings, scan modes, and leaf-page thresholds, an unlimited or one-partition cap, and four filter scopes. Focused tests cover parameter bounds, target density, and the secondary opt-in flag on a standalone database.

`maintenance-scenario.sql` builds a fragmented clustered index and stale statistics. The test performs a range scan and asserts the expected index and statistics candidates. It then rebuilds the index and refreshes statistics explicitly and checks that those candidates disappear. Before and after each assessment it compares table data checksums, index metadata, and statistics timestamps and counters to detect changes made by the procedure.

## Availability Groups

The readable-secondary example is explicitly skipped in CI. SQL Server supports availability groups on Linux, including read-scale groups without Pacemaker. Exercising this example needs at least two SQL Server instances, authenticated replication endpoints, and a database joined and readable on the secondary. That setup adds provisioning and synchronization to a job that otherwise runs one disposable server. The standalone read-only test checks assessment against a read-only database. The secondary opt-in guard and REDO behavior remain outside this suite. [Microsoft's overview of availability groups on Linux](https://learn.microsoft.com/en-us/sql/linux/sql-server-linux-availability-group-overview)
