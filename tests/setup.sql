CREATE DATABASE DBMaintenance;
GO
CREATE DATABASE YourDatabase;
GO
ALTER DATABASE YourDatabase SET AUTO_CREATE_STATISTICS OFF;
ALTER DATABASE YourDatabase SET AUTO_UPDATE_STATISTICS OFF;
GO
USE YourDatabase;
GO
CREATE TABLE dbo.Orders
(
    OrderID int NOT NULL CONSTRAINT PK_Orders PRIMARY KEY CLUSTERED,
    StatusCode int NOT NULL,
    Padding char(2800) NOT NULL
);

-- Two rows fit per page and leave density below the 80% nominal fill factor.
-- The clustered index clears the 1,000-page default.
INSERT dbo.Orders (OrderID, StatusCode, Padding)
SELECT value, 0, 'fixture'
FROM GENERATE_SERIES(1, 2400);

ALTER INDEX PK_Orders ON dbo.Orders REBUILD WITH (FILLFACTOR = 80);
CREATE INDEX IX_Orders_StatusCode ON dbo.Orders (StatusCode);
CREATE STATISTICS Orders_Status ON dbo.Orders (StatusCode) WITH FULLSCAN, NORECOMPUTE;
UPDATE dbo.Orders SET StatusCode = 1 WHERE OrderID <= 1200;

CREATE TABLE dbo.OrderNotes (NoteID int NOT NULL);
INSERT dbo.OrderNotes VALUES (1);
CREATE STATISTICS OrderNotes_NoteID ON dbo.OrderNotes (NoteID) WITH FULLSCAN;
GO

CREATE SCHEMA archive;
GO
CREATE TABLE archive.Orders (OrderID int NOT NULL CONSTRAINT PK_ArchiveOrders PRIMARY KEY);
INSERT archive.Orders VALUES (1);
UPDATE STATISTICS archive.Orders WITH FULLSCAN;
