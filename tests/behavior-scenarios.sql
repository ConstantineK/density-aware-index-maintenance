-- Isolate the larger fixtures from the small database used by README examples.
CREATE DATABASE BehaviorScenarios;
GO
ALTER DATABASE BehaviorScenarios SET RECOVERY SIMPLE;
ALTER DATABASE BehaviorScenarios SET AUTO_CREATE_STATISTICS OFF;
ALTER DATABASE BehaviorScenarios SET AUTO_UPDATE_STATISTICS OFF;
GO
USE BehaviorScenarios;
GO
-- Start with one wide row per leaf page, then shrink the payload in place.
-- At about 11% density, 40,000 pages can clear both 128 MiB thresholds.
CREATE TABLE dbo.SparsePages
(
    ID int NOT NULL CONSTRAINT PK_SparsePages PRIMARY KEY WITH (FILLFACTOR = 20),
    Payload varchar(4200) NOT NULL
);
INSERT dbo.SparsePages
SELECT value, REPLICATE('x', 4200) FROM GENERATE_SERIES(1, 40000);
UPDATE dbo.SparsePages SET Payload = REPLICATE('x', 880);
GO
-- Isolate the modification count and percentage conditions on separate stats.
CREATE TABLE dbo.StatsBoundaries
(
    ID int NOT NULL,
    BelowCount int NOT NULL,
    AtCount int NOT NULL
);
INSERT dbo.StatsBoundaries
SELECT value, 0, 0 FROM GENERATE_SERIES(1, 10000);
CREATE STATISTICS BelowCount ON dbo.StatsBoundaries (BelowCount) WITH FULLSCAN;
CREATE STATISTICS AtCount ON dbo.StatsBoundaries (AtCount) WITH FULLSCAN;

-- Both counts clear 5%, so the absolute floor decides eligibility.
UPDATE dbo.StatsBoundaries SET BelowCount = 1 WHERE ID <= 999;
UPDATE dbo.StatsBoundaries SET AtCount = 1 WHERE ID <= 1000;
GO
-- Use 25,000 rows so 4.99% and 5% both clear the 1,000-modification floor.
CREATE TABLE dbo.StatsPercent (ID int NOT NULL, BelowPercent int NOT NULL, AtPercent int NOT NULL);
INSERT dbo.StatsPercent SELECT value, 0, 0 FROM GENERATE_SERIES(1, 25000);
CREATE STATISTICS BelowPercent ON dbo.StatsPercent (BelowPercent) WITH FULLSCAN;
CREATE STATISTICS AtPercent ON dbo.StatsPercent (AtPercent) WITH FULLSCAN;
UPDATE dbo.StatsPercent SET BelowPercent = 1 WHERE ID <= 1248;
UPDATE dbo.StatsPercent SET AtPercent = 1 WHERE ID <= 1250;
GO
-- Over two million rows keep 100,000 changes below the 5% route.
CREATE TABLE dbo.StatsOverride (ID int NOT NULL, BelowOverride int NOT NULL, AtOverride int NOT NULL);
INSERT dbo.StatsOverride SELECT value, 0, 0 FROM GENERATE_SERIES(1, 2100000);
CREATE STATISTICS BelowOverride ON dbo.StatsOverride (BelowOverride) WITH FULLSCAN;
CREATE STATISTICS AtOverride ON dbo.StatsOverride (AtOverride) WITH FULLSCAN;
UPDATE dbo.StatsOverride SET BelowOverride = 1 WHERE ID <= 99999;
UPDATE dbo.StatsOverride SET AtOverride = 1 WHERE ID <= 100000;
GO
CREATE PARTITION FUNCTION PartitionAt100 (int) AS RANGE RIGHT FOR VALUES (100);
CREATE PARTITION SCHEME OrdersByID AS PARTITION PartitionAt100 ALL TO ([PRIMARY]);
CREATE TABLE dbo.PartitionedOrders
(
    ID int NOT NULL CONSTRAINT PK_PartitionedOrders PRIMARY KEY,
    Payload char(3000) NOT NULL
) ON OrdersByID (ID);

-- Both partitions are nonempty. The larger partition is the second one.
INSERT dbo.PartitionedOrders SELECT value, 'fixture' FROM GENERATE_SERIES(1, 1200);
