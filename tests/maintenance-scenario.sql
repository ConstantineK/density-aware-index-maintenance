CREATE DATABASE MaintenanceScenario;
GO
ALTER DATABASE MaintenanceScenario SET AUTO_CREATE_STATISTICS OFF;
ALTER DATABASE MaintenanceScenario SET AUTO_UPDATE_STATISTICS OFF;
GO
USE MaintenanceScenario;
GO
CREATE TABLE dbo.Orders
(
    OrderID int NOT NULL CONSTRAINT PK_ScenarioOrders PRIMARY KEY CLUSTERED,
    StatusCode int NOT NULL,
    Padding char(1800) NOT NULL
);

-- Fill the index with even keys, then insert odd keys into the existing ranges.
INSERT dbo.Orders (OrderID, StatusCode, Padding)
SELECT value * 2, 0, 'before split' FROM GENERATE_SERIES(1, 2000);
ALTER INDEX PK_ScenarioOrders ON dbo.Orders REBUILD WITH (FILLFACTOR = 100);
CREATE STATISTICS Scenario_Status ON dbo.Orders (StatusCode) WITH FULLSCAN;

INSERT dbo.Orders (OrderID, StatusCode, Padding)
SELECT value * 2 - 1, 1, 'after split' FROM GENERATE_SERIES(1, 2000);
