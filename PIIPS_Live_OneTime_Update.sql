/* ============================================================================
   PIIPS - one-time database update for LIVE
   Prepared 15-12-2026 by comparing PIIPS (development) with PIIPS_Staging2
   (copy of live).

   BEFORE: 1. Take a full backup of the live database.
           2. Stop the PIIPS service.
           3. In SSMS select the LIVE database in the drop-down, then Execute.
   AFTER:  Copy the new application files and start the PIIPS service.

   What it does - only adds what is missing:
     1. New columns              4. Two new templates and their values
     2. New statuses / type      5. Duplicate-protection indexes
     3. Missing template values  6. New / updated stored procedures
   It does not delete or change any invoice, user, vendor, mail setting, menu
   right, existing template value or folder path.

   All or nothing: any error cancels the whole update. Safe to run again.
   ============================================================================ */
SET NOCOUNT ON;
SET XACT_ABORT ON;
SET ANSI_NULLS ON;
SET QUOTED_IDENTIFIER ON;
GO
IF OBJECT_ID('dbo.tbl_Purchase_Header') IS NULL OR OBJECT_ID('dbo.tbl_Purchase_Tracker') IS NULL
   OR OBJECT_ID('dbo.tbl_Template') IS NULL OR OBJECT_ID('dbo.tbl_User') IS NULL
BEGIN
    RAISERROR('This is not a PIIPS database. Select the live PIIPS database first. Nothing was changed.', 16, 1);
    SET NOEXEC ON;
END
GO
PRINT 'Updating database: ' + DB_NAME();
BEGIN TRANSACTION;
GO
/* 1. New columns ----------------------------------------------------------- */
IF COL_LENGTH('dbo.tbl_Purchase_Tracker', 'IsDeleted') IS NULL ALTER TABLE dbo.tbl_Purchase_Tracker ADD IsDeleted BIT NOT NULL DEFAULT 0;
IF COL_LENGTH('dbo.tbl_Purchase_Tracker', 'DeletedByID') IS NULL ALTER TABLE dbo.tbl_Purchase_Tracker ADD DeletedByID INT NULL;
IF COL_LENGTH('dbo.tbl_Purchase_Tracker', 'DeletedDatetime') IS NULL ALTER TABLE dbo.tbl_Purchase_Tracker ADD DeletedDatetime DATETIME NULL;
IF COL_LENGTH('dbo.tbl_Template', 'AllowScannedPdfs') IS NULL ALTER TABLE dbo.tbl_Template ADD AllowScannedPdfs BIT NOT NULL DEFAULT 0;
IF COL_LENGTH('dbo.tbl_User', 'FullName') IS NULL ALTER TABLE dbo.tbl_User ADD FullName NVARCHAR(200) NULL;
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
/* 2. New statuses and invoice type ------------------------------------------ */
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_Status WHERE StatusName = N'NEW TEMPLATE') INSERT INTO dbo.tbl_Status (StatusName) VALUES (N'NEW TEMPLATE');
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_Status WHERE StatusName = N'DUPLICATE') INSERT INTO dbo.tbl_Status (StatusName) VALUES (N'DUPLICATE');
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_Status WHERE StatusName = N'UNSUPPORTED') INSERT INTO dbo.tbl_Status (StatusName) VALUES (N'UNSUPPORTED');
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_Status WHERE StatusName = N'INITIATED') INSERT INTO dbo.tbl_Status (StatusName) VALUES (N'INITIATED');
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_Status WHERE StatusName = N'EXTRACTED') INSERT INTO dbo.tbl_Status (StatusName) VALUES (N'EXTRACTED');
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_Status WHERE StatusName = N'BUYER ORDER NO DOESN''T EXIST') INSERT INTO dbo.tbl_Status (StatusName) VALUES (N'BUYER ORDER NO DOESN''T EXIST');
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_Status WHERE StatusName = N'G/L CODE DOESN''T EXIST') INSERT INTO dbo.tbl_Status (StatusName) VALUES (N'G/L CODE DOESN''T EXIST');
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_Status WHERE StatusName = N'SF PROCESSED') INSERT INTO dbo.tbl_Status (StatusName) VALUES (N'SF PROCESSED');
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_Status WHERE StatusName = N'PENDING IN SF') INSERT INTO dbo.tbl_Status (StatusName) VALUES (N'PENDING IN SF');
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_Status WHERE StatusName = N'DATA MISMATCH') INSERT INTO dbo.tbl_Status (StatusName) VALUES (N'DATA MISMATCH');
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_Status WHERE StatusName = N'READY TO LOAD') INSERT INTO dbo.tbl_Status (StatusName) VALUES (N'READY TO LOAD');
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_Status WHERE StatusName = N'LOADED') INSERT INTO dbo.tbl_Status (StatusName) VALUES (N'LOADED');
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_Status WHERE StatusName = N'POSTED') INSERT INTO dbo.tbl_Status (StatusName) VALUES (N'POSTED');
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_Status WHERE StatusName = N'COMPLETED') INSERT INTO dbo.tbl_Status (StatusName) VALUES (N'COMPLETED');
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_Status WHERE StatusName = N'EXCLUDED') INSERT INTO dbo.tbl_Status (StatusName) VALUES (N'EXCLUDED');
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_Status WHERE StatusName = N'REJECTED BY ACCOUNTS') INSERT INTO dbo.tbl_Status (StatusName) VALUES (N'REJECTED BY ACCOUNTS');
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_Status WHERE StatusName = N'MANUALLY UPDATED') INSERT INTO dbo.tbl_Status (StatusName) VALUES (N'MANUALLY UPDATED');
-- Display order on the Dashboard only; status ids never change.
UPDATE dbo.tbl_Status SET DisplayOrder = 0 WHERE StatusName = N'NEW TEMPLATE' AND ISNULL(DisplayOrder, -1) <> 0;
UPDATE dbo.tbl_Status SET DisplayOrder = 1 WHERE StatusName = N'DUPLICATE' AND ISNULL(DisplayOrder, -1) <> 1;
UPDATE dbo.tbl_Status SET DisplayOrder = 2 WHERE StatusName = N'UNSUPPORTED' AND ISNULL(DisplayOrder, -1) <> 2;
UPDATE dbo.tbl_Status SET DisplayOrder = 3 WHERE StatusName = N'INITIATED' AND ISNULL(DisplayOrder, -1) <> 3;
UPDATE dbo.tbl_Status SET DisplayOrder = 4 WHERE StatusName = N'EXTRACTED' AND ISNULL(DisplayOrder, -1) <> 4;
UPDATE dbo.tbl_Status SET DisplayOrder = 5 WHERE StatusName = N'BUYER ORDER NO DOESN''T EXIST' AND ISNULL(DisplayOrder, -1) <> 5;
UPDATE dbo.tbl_Status SET DisplayOrder = 6 WHERE StatusName = N'G/L CODE DOESN''T EXIST' AND ISNULL(DisplayOrder, -1) <> 6;
UPDATE dbo.tbl_Status SET DisplayOrder = 7 WHERE StatusName = N'SF PROCESSED' AND ISNULL(DisplayOrder, -1) <> 7;
UPDATE dbo.tbl_Status SET DisplayOrder = 8 WHERE StatusName = N'PENDING IN SF' AND ISNULL(DisplayOrder, -1) <> 8;
UPDATE dbo.tbl_Status SET DisplayOrder = 9 WHERE StatusName = N'DATA MISMATCH' AND ISNULL(DisplayOrder, -1) <> 9;
UPDATE dbo.tbl_Status SET DisplayOrder = 10 WHERE StatusName = N'READY TO LOAD' AND ISNULL(DisplayOrder, -1) <> 10;
UPDATE dbo.tbl_Status SET DisplayOrder = 11 WHERE StatusName = N'LOADED' AND ISNULL(DisplayOrder, -1) <> 11;
UPDATE dbo.tbl_Status SET DisplayOrder = 12 WHERE StatusName = N'POSTED' AND ISNULL(DisplayOrder, -1) <> 12;
UPDATE dbo.tbl_Status SET DisplayOrder = 13 WHERE StatusName = N'COMPLETED' AND ISNULL(DisplayOrder, -1) <> 13;
UPDATE dbo.tbl_Status SET DisplayOrder = 14 WHERE StatusName = N'EXCLUDED' AND ISNULL(DisplayOrder, -1) <> 14;
UPDATE dbo.tbl_Status SET DisplayOrder = 15 WHERE StatusName = N'REJECTED BY ACCOUNTS' AND ISNULL(DisplayOrder, -1) <> 15;
UPDATE dbo.tbl_Status SET DisplayOrder = 16 WHERE StatusName = N'MANUALLY UPDATED' AND ISNULL(DisplayOrder, -1) <> 16;
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_InvoiceType WHERE InvoiceTypeName = N'PART') INSERT INTO dbo.tbl_InvoiceType (InvoiceTypeName) VALUES (N'PART');
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_InvoiceType WHERE InvoiceTypeName = N'SERVICE') INSERT INTO dbo.tbl_InvoiceType (InvoiceTypeName) VALUES (N'SERVICE');
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_InvoiceType WHERE InvoiceTypeName = N'EXPENSES') INSERT INTO dbo.tbl_InvoiceType (InvoiceTypeName) VALUES (N'EXPENSES');
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
/* 3 + 4. New templates and missing template values. A template or value that
   already exists in live is left exactly as it is. */
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_Template WHERE TemplateKey = N'PT\EXPENSES\Services_Chennai')
    INSERT INTO dbo.tbl_Template (Entity, Name, TemplateKey, PONumberFormat, IsActive, CreatedDatetime, InvoiceType, AllowScannedPdfs)
    VALUES (N'PT', N'Services_Chennai', N'PT\EXPENSES\Services_Chennai', N'PTEXINV-2627-', 1, GETDATE(), N'EXPENSES', 1);
IF NOT EXISTS (SELECT 1 FROM dbo.tbl_Template WHERE TemplateKey = N'PT\SERVICE\Outlocation')
    INSERT INTO dbo.tbl_Template (Entity, Name, TemplateKey, PONumberFormat, IsActive, CreatedDatetime, InvoiceType, AllowScannedPdfs)
    VALUES (N'PT', N'Outlocation', N'PT\SERVICE\Outlocation', N'PTSRCINV-2627-', 1, GETDATE(), N'SERVICE', 1);

INSERT INTO dbo.tbl_TemplateStaticValue (TemplateId, SheetName, ColumnName, StaticValue, IsActive, CreatedDatetime)
SELECT t.Id, x.SheetName, x.ColumnName, x.StaticValue, 1, GETDATE()
FROM (VALUES
    (N'PT\SERVICE\Services_Chennai', N'Purchase Line', N'No.', N'40101004'),
    (N'PT\SERVICE\Services_Chennai', N'Purchase Line', N'Type', N'G/L Account'),
    (N'PT\EXPENSES\Services_Chennai', N'Purchase Header', N'Bal. Account Type', N'G/L Account'),
    (N'PT\EXPENSES\Services_Chennai', N'Purchase Header', N'Document Type', N'Invoice'),
    (N'PT\EXPENSES\Services_Chennai', N'Purchase Header', N'IC Status', N'New'),
    (N'PT\EXPENSES\Services_Chennai', N'Purchase Header', N'Is Employee', N'false'),
    (N'PT\EXPENSES\Services_Chennai', N'Purchase Header', N'Location Code', N'HO-CHN'),
    (N'PT\EXPENSES\Services_Chennai', N'Purchase Header', N'Location GST Reg. No.', N'33AABCP8005C2ZZ'),
    (N'PT\EXPENSES\Services_Chennai', N'Purchase Header', N'Ship-to Country/Region Code', N'IN'),
    (N'PT\EXPENSES\Services_Chennai', N'Purchase Header', N'Structure', N'GST'),
    (N'PT\EXPENSES\Services_Chennai', N'Purchase Header', N'Vendor Posting Group', N'EXP VENDOR'),
    (N'PT\EXPENSES\Services_Chennai', N'Purchase Line', N'Document Type', N'Invoice'),
    (N'PT\EXPENSES\Services_Chennai', N'Purchase Line', N'Location Code', N'HO-CHN'),
    (N'PT\EXPENSES\Services_Chennai', N'Purchase Line', N'Sub BU Code', N'501.5.21'),
    (N'PT\EXPENSES\Services_Chennai', N'Purchase Line', N'TDS Nature of Deduction', N'GOODS'),
    (N'PT\EXPENSES\Services_Chennai', N'Purchase Line', N'Type', N'G/L Account'),
    (N'PT\EXPENSES\Services_Chennai', N'Reservation Entry', N'Appl.-from Item Entry', N'0'),
    (N'PT\EXPENSES\Services_Chennai', N'Reservation Entry', N'Appl.-to Item Entry', N'0'),
    (N'PT\EXPENSES\Services_Chennai', N'Reservation Entry', N'Correction', N'false'),
    (N'PT\EXPENSES\Services_Chennai', N'Reservation Entry', N'Disallow Cancellation', N'false'),
    (N'PT\EXPENSES\Services_Chennai', N'Reservation Entry', N'Item Tracking', N'Lot and Serial No.'),
    (N'PT\EXPENSES\Services_Chennai', N'Reservation Entry', N'Location Code', N'SRCHN'),
    (N'PT\EXPENSES\Services_Chennai', N'Reservation Entry', N'Planning Flexibility', N'Unlimited'),
    (N'PT\EXPENSES\Services_Chennai', N'Reservation Entry', N'Positive', N'true'),
    (N'PT\EXPENSES\Services_Chennai', N'Reservation Entry', N'Qty. to Handle (Base)', N'1'),
    (N'PT\EXPENSES\Services_Chennai', N'Reservation Entry', N'Quantity Invoiced (Base)', N'0'),
    (N'PT\EXPENSES\Services_Chennai', N'Reservation Entry', N'Reservation Status', N'Surplus'),
    (N'PT\EXPENSES\Services_Chennai', N'Reservation Entry', N'Source Prod. Order Line', N'0'),
    (N'PT\EXPENSES\Services_Chennai', N'Reservation Entry', N'Source Subtype', N'1'),
    (N'PT\EXPENSES\Services_Chennai', N'Reservation Entry', N'Source Type', N'39'),
    (N'PT\EXPENSES\Services_Chennai', N'Reservation Entry', N'Suppressed Action Msg.', N'false'),
    (N'PT\EXPENSES\Services_Chennai', N'Reservation Entry', N'Untracked Surplus', N'true'),
    (N'PT\SERVICE\Outlocation', N'Purchase Header', N'Bal. Account Type', N'G/L Account'),
    (N'PT\SERVICE\Outlocation', N'Purchase Header', N'Document Type', N'Invoice'),
    (N'PT\SERVICE\Outlocation', N'Purchase Header', N'IC Status', N'New'),
    (N'PT\SERVICE\Outlocation', N'Purchase Header', N'Is Employee', N'false'),
    (N'PT\SERVICE\Outlocation', N'Purchase Header', N'Location Code', N'SRCHN'),
    (N'PT\SERVICE\Outlocation', N'Purchase Header', N'Location GST Reg. No.', N'33AABCP8005C2ZZ'),
    (N'PT\SERVICE\Outlocation', N'Purchase Header', N'Ship-to Country/Region Code', N'IN'),
    (N'PT\SERVICE\Outlocation', N'Purchase Header', N'Structure', N'GST'),
    (N'PT\SERVICE\Outlocation', N'Purchase Header', N'Vendor Posting Group', N'SERV VEND'),
    (N'PT\SERVICE\Outlocation', N'Purchase Line', N'Document Type', N'Invoice'),
    (N'PT\SERVICE\Outlocation', N'Purchase Line', N'Location Code', N'SRCHN'),
    (N'PT\SERVICE\Outlocation', N'Purchase Line', N'No.', N'40101011'),
    (N'PT\SERVICE\Outlocation', N'Purchase Line', N'Type', N'G/L Account'),
    (N'PT\SERVICE\Outlocation', N'Reservation Entry', N'Appl.-from Item Entry', N'0'),
    (N'PT\SERVICE\Outlocation', N'Reservation Entry', N'Appl.-to Item Entry', N'0'),
    (N'PT\SERVICE\Outlocation', N'Reservation Entry', N'Correction', N'false'),
    (N'PT\SERVICE\Outlocation', N'Reservation Entry', N'Disallow Cancellation', N'false'),
    (N'PT\SERVICE\Outlocation', N'Reservation Entry', N'Item Tracking', N'Lot and Serial No.'),
    (N'PT\SERVICE\Outlocation', N'Reservation Entry', N'Location Code', N'SRCHN'),
    (N'PT\SERVICE\Outlocation', N'Reservation Entry', N'Planning Flexibility', N'Unlimited'),
    (N'PT\SERVICE\Outlocation', N'Reservation Entry', N'Positive', N'true'),
    (N'PT\SERVICE\Outlocation', N'Reservation Entry', N'Qty. to Handle (Base)', N'1'),
    (N'PT\SERVICE\Outlocation', N'Reservation Entry', N'Quantity Invoiced (Base)', N'0'),
    (N'PT\SERVICE\Outlocation', N'Reservation Entry', N'Reservation Status', N'Surplus'),
    (N'PT\SERVICE\Outlocation', N'Reservation Entry', N'Source Prod. Order Line', N'0'),
    (N'PT\SERVICE\Outlocation', N'Reservation Entry', N'Source Subtype', N'1'),
    (N'PT\SERVICE\Outlocation', N'Reservation Entry', N'Source Type', N'39'),
    (N'PT\SERVICE\Outlocation', N'Reservation Entry', N'Suppressed Action Msg.', N'false'),
    (N'PT\SERVICE\Outlocation', N'Reservation Entry', N'Untracked Surplus', N'true')
) x (TemplateKey, SheetName, ColumnName, StaticValue)
JOIN dbo.tbl_Template t ON t.TemplateKey = x.TemplateKey COLLATE DATABASE_DEFAULT
WHERE NOT EXISTS (SELECT 1 FROM dbo.tbl_TemplateStaticValue v
                  WHERE v.TemplateId = t.Id
                    AND v.SheetName = x.SheetName COLLATE DATABASE_DEFAULT
                    AND v.ColumnName = x.ColumnName COLLATE DATABASE_DEFAULT);
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
/* 5. Duplicate-protection indexes that live is missing. Skipped, with a
   message, if live already holds duplicates. */
IF NOT EXISTS (SELECT 1 FROM sys.indexes i WHERE i.object_id = OBJECT_ID('dbo.tbl_FieldMapping') AND i.is_unique = 1
               AND (SELECT COUNT(*) FROM sys.index_columns k WHERE k.object_id = i.object_id AND k.index_id = i.index_id) = 2
               AND (SELECT COUNT(*) FROM sys.index_columns k JOIN sys.columns c ON c.object_id = k.object_id AND c.column_id = k.column_id
                    WHERE k.object_id = i.object_id AND k.index_id = i.index_id AND c.name IN ('SheetName','ColumnName')) = 2)
BEGIN
    IF EXISTS (SELECT 1 FROM dbo.tbl_FieldMapping GROUP BY SheetName, ColumnName HAVING COUNT(*) > 1)
        PRINT 'Skipped UQ_FieldMapping_Key: tbl_FieldMapping already has duplicates.';
    ELSE
        CREATE UNIQUE INDEX UQ_FieldMapping_Key ON dbo.tbl_FieldMapping (SheetName, ColumnName);
END
IF NOT EXISTS (SELECT 1 FROM sys.indexes i WHERE i.object_id = OBJECT_ID('dbo.tbl_InvoiceType') AND i.is_unique = 1
               AND (SELECT COUNT(*) FROM sys.index_columns k WHERE k.object_id = i.object_id AND k.index_id = i.index_id) = 1
               AND (SELECT COUNT(*) FROM sys.index_columns k JOIN sys.columns c ON c.object_id = k.object_id AND c.column_id = k.column_id
                    WHERE k.object_id = i.object_id AND k.index_id = i.index_id AND c.name IN ('InvoiceTypeName')) = 1)
BEGIN
    IF EXISTS (SELECT 1 FROM dbo.tbl_InvoiceType GROUP BY InvoiceTypeName HAVING COUNT(*) > 1)
        PRINT 'Skipped UQ_InvoiceType_Key: tbl_InvoiceType already has duplicates.';
    ELSE
        CREATE UNIQUE INDEX UQ_InvoiceType_Key ON dbo.tbl_InvoiceType (InvoiceTypeName);
END
IF NOT EXISTS (SELECT 1 FROM sys.indexes i WHERE i.object_id = OBJECT_ID('dbo.tbl_ProcessedFiles') AND i.is_unique = 1
               AND (SELECT COUNT(*) FROM sys.index_columns k WHERE k.object_id = i.object_id AND k.index_id = i.index_id) = 1
               AND (SELECT COUNT(*) FROM sys.index_columns k JOIN sys.columns c ON c.object_id = k.object_id AND c.column_id = k.column_id
                    WHERE k.object_id = i.object_id AND k.index_id = i.index_id AND c.name IN ('FileName')) = 1)
BEGIN
    IF EXISTS (SELECT 1 FROM dbo.tbl_ProcessedFiles GROUP BY FileName HAVING COUNT(*) > 1)
        PRINT 'Skipped UQ_ProcessedFiles_Key: tbl_ProcessedFiles already has duplicates.';
    ELSE
        CREATE UNIQUE INDEX UQ_ProcessedFiles_Key ON dbo.tbl_ProcessedFiles (FileName);
END
IF NOT EXISTS (SELECT 1 FROM sys.indexes i WHERE i.object_id = OBJECT_ID('dbo.tbl_SheetColumn') AND i.is_unique = 1
               AND (SELECT COUNT(*) FROM sys.index_columns k WHERE k.object_id = i.object_id AND k.index_id = i.index_id) = 2
               AND (SELECT COUNT(*) FROM sys.index_columns k JOIN sys.columns c ON c.object_id = k.object_id AND c.column_id = k.column_id
                    WHERE k.object_id = i.object_id AND k.index_id = i.index_id AND c.name IN ('SheetName','ColumnName')) = 2)
BEGIN
    IF EXISTS (SELECT 1 FROM dbo.tbl_SheetColumn GROUP BY SheetName, ColumnName HAVING COUNT(*) > 1)
        PRINT 'Skipped UQ_SheetColumn_Key: tbl_SheetColumn already has duplicates.';
    ELSE
        CREATE UNIQUE INDEX UQ_SheetColumn_Key ON dbo.tbl_SheetColumn (SheetName, ColumnName);
END
IF NOT EXISTS (SELECT 1 FROM sys.indexes i WHERE i.object_id = OBJECT_ID('dbo.tbl_Status') AND i.is_unique = 1
               AND (SELECT COUNT(*) FROM sys.index_columns k WHERE k.object_id = i.object_id AND k.index_id = i.index_id) = 1
               AND (SELECT COUNT(*) FROM sys.index_columns k JOIN sys.columns c ON c.object_id = k.object_id AND c.column_id = k.column_id
                    WHERE k.object_id = i.object_id AND k.index_id = i.index_id AND c.name IN ('StatusName')) = 1)
BEGIN
    IF EXISTS (SELECT 1 FROM dbo.tbl_Status GROUP BY StatusName HAVING COUNT(*) > 1)
        PRINT 'Skipped UQ_Status_Key: tbl_Status already has duplicates.';
    ELSE
        CREATE UNIQUE INDEX UQ_Status_Key ON dbo.tbl_Status (StatusName);
END
IF NOT EXISTS (SELECT 1 FROM sys.indexes i WHERE i.object_id = OBJECT_ID('dbo.tbl_Template') AND i.is_unique = 1
               AND (SELECT COUNT(*) FROM sys.index_columns k WHERE k.object_id = i.object_id AND k.index_id = i.index_id) = 1
               AND (SELECT COUNT(*) FROM sys.index_columns k JOIN sys.columns c ON c.object_id = k.object_id AND c.column_id = k.column_id
                    WHERE k.object_id = i.object_id AND k.index_id = i.index_id AND c.name IN ('TemplateKey')) = 1)
BEGIN
    IF EXISTS (SELECT 1 FROM dbo.tbl_Template GROUP BY TemplateKey HAVING COUNT(*) > 1)
        PRINT 'Skipped UQ_Template_Key: tbl_Template already has duplicates.';
    ELSE
        CREATE UNIQUE INDEX UQ_Template_Key ON dbo.tbl_Template (TemplateKey);
END
IF NOT EXISTS (SELECT 1 FROM sys.indexes i WHERE i.object_id = OBJECT_ID('dbo.tbl_TemplateStaticValue') AND i.is_unique = 1
               AND (SELECT COUNT(*) FROM sys.index_columns k WHERE k.object_id = i.object_id AND k.index_id = i.index_id) = 3
               AND (SELECT COUNT(*) FROM sys.index_columns k JOIN sys.columns c ON c.object_id = k.object_id AND c.column_id = k.column_id
                    WHERE k.object_id = i.object_id AND k.index_id = i.index_id AND c.name IN ('TemplateId','SheetName','ColumnName')) = 3)
BEGIN
    IF EXISTS (SELECT 1 FROM dbo.tbl_TemplateStaticValue GROUP BY TemplateId, SheetName, ColumnName HAVING COUNT(*) > 1)
        PRINT 'Skipped UQ_TemplateStaticValue_Key: tbl_TemplateStaticValue already has duplicates.';
    ELSE
        CREATE UNIQUE INDEX UQ_TemplateStaticValue_Key ON dbo.tbl_TemplateStaticValue (TemplateId, SheetName, ColumnName);
END
IF NOT EXISTS (SELECT 1 FROM sys.indexes i WHERE i.object_id = OBJECT_ID('dbo.tbl_User') AND i.is_unique = 1
               AND (SELECT COUNT(*) FROM sys.index_columns k WHERE k.object_id = i.object_id AND k.index_id = i.index_id) = 1
               AND (SELECT COUNT(*) FROM sys.index_columns k JOIN sys.columns c ON c.object_id = k.object_id AND c.column_id = k.column_id
                    WHERE k.object_id = i.object_id AND k.index_id = i.index_id AND c.name IN ('UserName')) = 1)
BEGIN
    IF EXISTS (SELECT 1 FROM dbo.tbl_User GROUP BY UserName HAVING COUNT(*) > 1)
        PRINT 'Skipped UQ_User_Key: tbl_User already has duplicates.';
    ELSE
        CREATE UNIQUE INDEX UQ_User_Key ON dbo.tbl_User (UserName);
END
IF NOT EXISTS (SELECT 1 FROM sys.indexes i WHERE i.object_id = OBJECT_ID('dbo.tbl_UserType') AND i.is_unique = 1
               AND (SELECT COUNT(*) FROM sys.index_columns k WHERE k.object_id = i.object_id AND k.index_id = i.index_id) = 1
               AND (SELECT COUNT(*) FROM sys.index_columns k JOIN sys.columns c ON c.object_id = k.object_id AND c.column_id = k.column_id
                    WHERE k.object_id = i.object_id AND k.index_id = i.index_id AND c.name IN ('UserTypeName')) = 1)
BEGIN
    IF EXISTS (SELECT 1 FROM dbo.tbl_UserType GROUP BY UserTypeName HAVING COUNT(*) > 1)
        PRINT 'Skipped UQ_UserType_Key: tbl_UserType already has duplicates.';
    ELSE
        CREATE UNIQUE INDEX UQ_UserType_Key ON dbo.tbl_UserType (UserTypeName);
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
/* 6. Stored procedures (same definitions the application creates at start) ---- */
CREATE OR ALTER PROCEDURE dbo.usp_SaveSheetColumns
    @Rows   dbo.SheetColumnTVP READONLY,
    @UserId INT = NULL
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_SaveSheetColumns @Rows=@SheetCols /* ('Purchase Header','InvoiceNo',1) */, @UserId=7
    MERGE dbo.tbl_SheetColumn AS t
    USING @Rows AS s
        ON t.SheetName = s.SheetName AND t.ColumnName = s.ColumnName
    WHEN MATCHED AND (t.SortOrder <> s.SortOrder OR t.IsActive = 0) THEN
        UPDATE SET t.SortOrder = s.SortOrder, t.IsActive = 1,
                   t.ModifiedById = @UserId, t.ModifiedDatetime = GETDATE()
    WHEN NOT MATCHED BY TARGET THEN
        INSERT (SheetName, ColumnName, SortOrder, CreatedById, CreatedDatetime, IsActive)
        VALUES (s.SheetName, s.ColumnName, s.SortOrder, @UserId, GETDATE(), 1)
    WHEN NOT MATCHED BY SOURCE
         AND t.SheetName IN (SELECT DISTINCT SheetName FROM @Rows)
         AND t.IsActive = 1 THEN
        UPDATE SET t.IsActive = 0,
                   t.ModifiedById = @UserId, t.ModifiedDatetime = GETDATE();
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_SaveFieldMapping
    @Rows   dbo.FieldMappingTVP READONLY,
    @UserId INT = NULL
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_SaveFieldMapping @Rows=@FieldMap /* ('Purchase Header','InvoiceNo','invoice_no') */, @UserId=7
    -- SQL Server allows only one WHEN MATCHED ... UPDATE, so a single
    -- clause handles both cases via CASE: a blank incoming value
    -- deactivates the row; a non-blank value (re)activates + updates it.
    MERGE dbo.tbl_FieldMapping AS t
    USING @Rows AS s
        ON t.SheetName = s.SheetName AND t.ColumnName = s.ColumnName
    WHEN MATCHED AND (
             (NULLIF(LTRIM(RTRIM(s.JsonField)), '') IS NULL AND t.IsActive = 1)
          OR (NULLIF(LTRIM(RTRIM(s.JsonField)), '') IS NOT NULL
                AND (ISNULL(t.JsonField, '') <> s.JsonField OR t.IsActive = 0))
         ) THEN
        UPDATE SET
            t.JsonField = CASE
                WHEN NULLIF(LTRIM(RTRIM(s.JsonField)), '') IS NULL THEN t.JsonField
                ELSE s.JsonField END,
            t.IsActive = CASE
                WHEN NULLIF(LTRIM(RTRIM(s.JsonField)), '') IS NULL THEN 0
                ELSE 1 END,
            t.ModifiedById = @UserId, t.ModifiedDatetime = GETDATE()
    WHEN NOT MATCHED BY TARGET
         AND NULLIF(LTRIM(RTRIM(s.JsonField)), '') IS NOT NULL THEN
        INSERT (SheetName, ColumnName, JsonField, CreatedById, CreatedDatetime, IsActive)
        VALUES (s.SheetName, s.ColumnName, s.JsonField, @UserId, GETDATE(), 1);
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_SaveTemplate
    @Entity         NVARCHAR(20),
    @Name           NVARCHAR(400),
    @TemplateKey    NVARCHAR(500),
    @PONumberFormat NVARCHAR(100) = NULL,
    @Static         dbo.TemplateStaticTVP READONLY,
    @UserId         INT = NULL,
    @InvoiceType    NVARCHAR(20) = NULL,
    @OldTemplateKey NVARCHAR(500) = NULL,
    @AllowScannedPdfs BIT = 0
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_SaveTemplate @Entity='SPR', @Name='Bosch', @TemplateKey='SPR\PART\Bosch', @PONumberFormat='SPRPUR/2026/', @Static=@StaticVals, @UserId=7, @InvoiceType='PART'
    -- Renaming a template (Template Edit screen's Template name field)
    -- passes @OldTemplateKey = the key being edited, @TemplateKey = the
    -- new one - looked up by the OLD key so the SAME row (and its
    -- already-associated tbl_TemplateStaticValue rows, FK'd by
    -- TemplateId, not by key) gets its Name/TemplateKey updated in
    -- place, rather than this becoming a brand new template that
    -- leaves the old one behind. A plain (non-rename) save always
    -- passes @OldTemplateKey = NULL, so COALESCE just falls back to
    -- the unchanged @TemplateKey lookup.
    DECLARE @TemplateId INT;
    SELECT @TemplateId = Id FROM dbo.tbl_Template
     WHERE TemplateKey = COALESCE(@OldTemplateKey, @TemplateKey);

    IF @TemplateId IS NULL
    BEGIN
        INSERT INTO dbo.tbl_Template
            (Entity, Name, TemplateKey, PONumberFormat, InvoiceType, CreatedById, CreatedDatetime, IsActive, AllowScannedPdfs)
        VALUES (@Entity, @Name, @TemplateKey, @PONumberFormat, @InvoiceType, @UserId, GETDATE(), 1, @AllowScannedPdfs);
        SET @TemplateId = SCOPE_IDENTITY();
    END
    ELSE
    BEGIN
        UPDATE dbo.tbl_Template
           SET Entity = @Entity, Name = @Name, TemplateKey = @TemplateKey, PONumberFormat = @PONumberFormat,
               InvoiceType = @InvoiceType, AllowScannedPdfs = @AllowScannedPdfs,
               IsActive = 1, ModifiedById = @UserId, ModifiedDatetime = GETDATE()
         WHERE Id = @TemplateId;
    END

    MERGE dbo.tbl_TemplateStaticValue AS t
    USING (SELECT SheetName, ColumnName, StaticValue FROM @Static) AS s
        ON t.TemplateId = @TemplateId
       AND t.SheetName = s.SheetName AND t.ColumnName = s.ColumnName
    WHEN MATCHED AND (ISNULL(t.StaticValue, '') <> ISNULL(s.StaticValue, '')
                      OR t.IsActive = 0) THEN
        UPDATE SET t.StaticValue = s.StaticValue, t.IsActive = 1,
                   t.ModifiedById = @UserId, t.ModifiedDatetime = GETDATE()
    WHEN NOT MATCHED BY TARGET THEN
        INSERT (TemplateId, SheetName, ColumnName, StaticValue, CreatedById, CreatedDatetime, IsActive)
        VALUES (@TemplateId, s.SheetName, s.ColumnName, s.StaticValue, @UserId, GETDATE(), 1)
    WHEN NOT MATCHED BY SOURCE
         AND t.TemplateId = @TemplateId AND t.IsActive = 1 THEN
        UPDATE SET t.IsActive = 0,
                   t.ModifiedById = @UserId, t.ModifiedDatetime = GETDATE();

    SELECT @TemplateId AS TemplateId;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_DeleteTemplate
    @TemplateKey NVARCHAR(500),
    @UserId      INT = NULL
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_DeleteTemplate @TemplateKey='SPR\Bosch', @UserId=7
    DECLARE @TemplateId INT;
    SELECT @TemplateId = Id FROM dbo.tbl_Template
     WHERE TemplateKey = @TemplateKey AND IsActive = 1;

    IF @TemplateId IS NULL
    BEGIN
        SELECT 0 AS Deleted;
        RETURN;
    END

    UPDATE dbo.tbl_Template
       SET IsActive = 0, ModifiedById = @UserId, ModifiedDatetime = GETDATE()
     WHERE Id = @TemplateId;
    UPDATE dbo.tbl_TemplateStaticValue
       SET IsActive = 0, ModifiedById = @UserId, ModifiedDatetime = GETDATE()
     WHERE TemplateId = @TemplateId AND IsActive = 1;

    SELECT 1 AS Deleted;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_ActivateTemplate
    @TemplateKey NVARCHAR(500),
    @UserId      INT = NULL
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_ActivateTemplate @TemplateKey='SPR\Bosch', @UserId=7
    DECLARE @TemplateId INT;
    SELECT @TemplateId = Id FROM dbo.tbl_Template
     WHERE TemplateKey = @TemplateKey AND IsActive = 0;

    IF @TemplateId IS NULL
    BEGIN
        SELECT 0 AS Activated;
        RETURN;
    END

    UPDATE dbo.tbl_Template
       SET IsActive = 1, ModifiedById = @UserId, ModifiedDatetime = GETDATE()
     WHERE Id = @TemplateId;
    -- Restores every static value the template had at the moment it was
    -- deactivated (usp_DeleteTemplate turns the whole set off together) -
    -- not a per-field undo, just the mirror image of that same delete.
    UPDATE dbo.tbl_TemplateStaticValue
       SET IsActive = 1, ModifiedById = @UserId, ModifiedDatetime = GETDATE()
     WHERE TemplateId = @TemplateId AND IsActive = 0;

    SELECT 1 AS Activated;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_SoftDeleteBatch
    @BatchName NVARCHAR(200),
    @UserId    INT = NULL
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_SoftDeleteBatch @BatchName='PIIPS_Batch_20260722_101500', @UserId=7
    UPDATE dbo.tbl_Purchase_Tracker
       SET IsDeleted = 1, DeletedByID = @UserId, DeletedDatetime = GETDATE(),
           LastModifiedById = @UserId, LastModifiedDatetime = GETDATE()
     WHERE BatchName = @BatchName AND ISNULL(IsDeleted, 0) = 0;

    SELECT @@ROWCOUNT AS Affected;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_SoftDeleteAllBatches
    @UserId INT = NULL
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_SoftDeleteAllBatches @UserId=7
    UPDATE dbo.tbl_Purchase_Tracker
       SET IsDeleted = 1, DeletedByID = @UserId, DeletedDatetime = GETDATE(),
           LastModifiedById = @UserId, LastModifiedDatetime = GETDATE()
     WHERE BatchName IS NOT NULL AND ISNULL(IsDeleted, 0) = 0;

    SELECT @@ROWCOUNT AS Affected;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_SaveInvoiceBatch
    @HeaderCols      NVARCHAR(MAX),
    @LineCols        NVARCHAR(MAX),
    @ResCols         NVARCHAR(MAX),
    @Headers         NVARCHAR(MAX),
    @Lines           NVARCHAR(MAX),
    @Reservations    NVARCHAR(MAX),
    @StartedByID     INT = NULL,
    @StartedDatetime DATETIME2 = NULL,
    @StatusName      NVARCHAR(150) = NULL
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_SaveInvoiceBatch @HeaderCols='["InvoiceNo"]', @LineCols='["Description"]', @ResCols='["Serial No."]', @Headers='[{"InvoiceNo":"INV-001","_gid":0}]', @Lines='[{"Description":"Oil Filter","_gid":0}]', @Reservations='[]', @StartedByID=7, @StartedDatetime='2026-07-22T10:15:00', @StatusName='EXTRACTED'

    -- [No.]/[Document No.]/[Source ID]/[Entry No.] are all deliberately
    -- left blank at save time - a real, unique Document No./Entry No.
    -- is only minted at Excel-download time (see database.fetch_batch/
    -- _assign_document_numbers/_assign_entry_numbers), resolving
    -- PO_Number_Format live from the template rather than storing it
    -- on the header at all.

    DECLARE @sql NVARCHAR(MAX), @cols NVARCHAR(MAX), @with NVARCHAR(MAX);

    CREATE TABLE #hmap (_gid INT PRIMARY KEY, HeaderId INT);

    -- Purchase Header: insert all, capture (source _gid -> new Id).
    SELECT
        @cols = STRING_AGG(QUOTENAME([value]), N', '),
        @with = STRING_AGG(
            QUOTENAME([value]) + N' NVARCHAR(MAX) ' +
            -- Only escape the double-quote that would terminate the
            -- path's quoted key segment. STRING_ESCAPE(..., 'json') was
            -- used here before, but it also escapes '/' to '\/' (valid
            -- JSON) — and OPENJSON's path parser does NOT unescape that
            -- back to '/' when matching, so ANY column name containing
            -- a slash (e.g. "Ship-to Country/Region Code",
            -- "HSN/SAC Code") silently came back NULL on every insert.
            QUOTENAME(N'$."' + REPLACE([value], '"', '"') + N'"', N''''),
            N', ')
    FROM OPENJSON(@HeaderCols);

    IF @cols IS NOT NULL
    BEGIN
        SET @sql = N'
        MERGE dbo.tbl_Purchase_Header AS t
        USING (SELECT [_gid], ' + @cols + N'
               FROM OPENJSON(@Headers)
               WITH ([_gid] INT ''$._gid'', ' + @with + N')) AS s
        ON 1 = 0
        WHEN NOT MATCHED THEN
            INSERT (' + @cols + N') VALUES (' + @cols + N')
        OUTPUT s.[_gid], inserted.Id INTO #hmap(_gid, HeaderId);';
        EXEC sp_executesql @sql, N'@Headers NVARCHAR(MAX)', @Headers = @Headers;
    END

    -- Purchase tracker: one row per new header (1:1). InitiatedBy/At come
    -- from each header's source file; the status name and IsActive are
    -- per-invoice (carried in the JSON as _StatusName / _IsActive) so the
    -- Service First outcome can flag each invoice independently.
    -- LastModifiedDatetime is stamped here too (same as CreatedDatetime)
    -- rather than left NULL until some later action touches the row -
    -- usp_ExpireStaleUnresolved measures "how long has this sat
    -- unresolved" off it, and a row nobody has ever touched needs a
    -- real starting timestamp to age from.
    IF OBJECT_ID('dbo.tbl_Purchase_Tracker') IS NOT NULL
    BEGIN
        INSERT INTO dbo.tbl_Purchase_Tracker
            (Purchase_Header_ID, InitiatedByID, InitiatedDatetime,
             StartedByID, StartedDatetime, BatchName, StatusID, IsActive,
             SyncedByID, SyncedDatetime, IsSynced, FileName, TemplateFormat,
             InvoiceTypeID, BuyerOrderNo, SourceJson, PageStart, PageEnd,
             CreatedById, CreatedDatetime, LastModifiedById, LastModifiedDatetime)
        SELECT m.HeaderId, s._InitById, s._InitAt,
               @StartedByID, @StartedDatetime, s._BatchName,
               st.StatusId, ISNULL(s._IsActive, 1),
               CASE WHEN ISNULL(s._Synced, 0) = 1 THEN 1 ELSE NULL END,
               CASE WHEN ISNULL(s._Synced, 0) = 1 THEN GETDATE() ELSE NULL END,
               ISNULL(s._Synced, 0),
               s._FileName, s._Format,
               it.InvoiceTypeId, s._BuyerOrderNo, s._SourceJson, s._PageStart, s._PageEnd,
               @StartedByID, GETDATE(), @StartedByID, GETDATE()
        FROM OPENJSON(@Headers)
             WITH ([_gid] INT '$._gid',
                   [_InitById] INT '$._InitById',
                   [_InitAt] DATETIME2 '$._InitAt',
                   [_BatchName] NVARCHAR(200) '$._BatchName',
                   [_StatusName] NVARCHAR(150) '$._StatusName',
                   [_IsActive] BIT '$._IsActive',
                   [_Synced] BIT '$._Synced',
                   [_FileName] NVARCHAR(400) '$._FileName',
                   [_Format] NVARCHAR(100) '$._Format',
                   [_InvoiceType] NVARCHAR(20) '$._InvoiceType',
                   [_BuyerOrderNo] NVARCHAR(200) '$._BuyerOrderNo',
                   [_SourceJson] NVARCHAR(1000) '$._SourceJson',
                   [_PageStart] INT '$._PageStart',
                   [_PageEnd] INT '$._PageEnd') s
        JOIN #hmap m ON m._gid = s.[_gid]
        LEFT JOIN dbo.tbl_status st
               ON st.StatusName = ISNULL(s._StatusName, @StatusName)
        LEFT JOIN dbo.tbl_InvoiceType it
               ON it.InvoiceTypeName = s._InvoiceType;
    END

    -- Link each input-file log row to the header it produced, stamping
    -- the Purchase_Header_ID (relationship) and its Vendor Invoice No.
    IF OBJECT_ID('dbo.tbl_InputFile_Log') IS NOT NULL
    BEGIN
        UPDATE l
           SET l.Purchase_Header_ID = m.HeaderId,
               l.[Vendor Invoice No.] = s.InvoiceNo
        FROM dbo.tbl_InputFile_Log l
        JOIN OPENJSON(@Headers)
             WITH ([_gid] INT '$._gid',
                   [_rel] NVARCHAR(1000) '$._rel',
                   [InvoiceNo] NVARCHAR(200) '$.InvoiceNo') s
             ON l.RelPath = s.[_rel]
        JOIN #hmap m ON m._gid = s.[_gid];
    END

    -- Purchase Line: insert with resolved Purchase_Header_ID.
    SELECT
        @cols = STRING_AGG(QUOTENAME([value]), N', '),
        @with = STRING_AGG(
            QUOTENAME([value]) + N' NVARCHAR(MAX) ' +
            -- Only escape the double-quote that would terminate the
            -- path's quoted key segment. STRING_ESCAPE(..., 'json') was
            -- used here before, but it also escapes '/' to '\/' (valid
            -- JSON) — and OPENJSON's path parser does NOT unescape that
            -- back to '/' when matching, so ANY column name containing
            -- a slash (e.g. "Ship-to Country/Region Code",
            -- "HSN/SAC Code") silently came back NULL on every insert.
            QUOTENAME(N'$."' + REPLACE([value], '"', '"') + N'"', N''''),
            N', ')
    FROM OPENJSON(@LineCols);

    IF @cols IS NOT NULL
    BEGIN
        SET @sql = N'
        INSERT INTO dbo.tbl_Purchase_Line (' + @cols + N', [Purchase_Header_ID])
        SELECT ' + @cols + N', m.HeaderId
        FROM OPENJSON(@Lines)
             WITH ([_gid] INT ''$._gid'', ' + @with + N') AS s
        JOIN #hmap m ON m._gid = s.[_gid];';
        EXEC sp_executesql @sql, N'@Lines NVARCHAR(MAX)', @Lines = @Lines;
    END

    -- Reservation Entry: insert with resolved Purchase_Header_ID.
    SELECT
        @cols = STRING_AGG(QUOTENAME([value]), N', '),
        @with = STRING_AGG(
            QUOTENAME([value]) + N' NVARCHAR(MAX) ' +
            -- Only escape the double-quote that would terminate the
            -- path's quoted key segment. STRING_ESCAPE(..., 'json') was
            -- used here before, but it also escapes '/' to '\/' (valid
            -- JSON) — and OPENJSON's path parser does NOT unescape that
            -- back to '/' when matching, so ANY column name containing
            -- a slash (e.g. "Ship-to Country/Region Code",
            -- "HSN/SAC Code") silently came back NULL on every insert.
            QUOTENAME(N'$."' + REPLACE([value], '"', '"') + N'"', N''''),
            N', ')
    FROM OPENJSON(@ResCols);

    IF @cols IS NOT NULL
    BEGIN
        SET @sql = N'
        INSERT INTO dbo.tbl_Reservation_Entry (' + @cols + N', [Purchase_Header_ID])
        SELECT ' + @cols + N', m.HeaderId
        FROM OPENJSON(@Reservations)
             WITH ([_gid] INT ''$._gid'', ' + @with + N') AS s
        JOIN #hmap m ON m._gid = s.[_gid];';
        EXEC sp_executesql @sql, N'@Reservations NVARCHAR(MAX)', @Reservations = @Reservations;
    END

    DROP TABLE #hmap;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_ExpireStaleUnresolved
    @Days INT
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_ExpireStaleUnresolved @Days=10
    IF OBJECT_ID('dbo.tbl_Purchase_Tracker') IS NULL OR OBJECT_ID('dbo.tbl_status') IS NULL
    BEGIN
        SELECT CAST(NULL AS NVARCHAR(400)) AS FileName WHERE 1 = 0;
        RETURN;
    END
    DECLARE @StaleIds TABLE (StatusId INT);
    INSERT INTO @StaleIds
    SELECT StatusId FROM dbo.tbl_status
     WHERE StatusName IN ('DATA MISMATCH', 'EXCLUDED', 'NEW TEMPLATE',
                           'BUYER ORDER NO DOESN''T EXIST',
                           'NAV VENDOR CODE DOESN''T EXIST');
    DECLARE @ManuallyUpdatedId INT = (SELECT StatusId FROM dbo.tbl_status WHERE StatusName = 'MANUALLY UPDATED');
    IF NOT EXISTS (SELECT 1 FROM @StaleIds) OR @ManuallyUpdatedId IS NULL
    BEGIN
        SELECT CAST(NULL AS NVARCHAR(400)) AS FileName WHERE 1 = 0;
        RETURN;
    END

    -- FileName of every row this expires, so the caller can also move
    -- each PDF into the Manually Updated folder (this UPDATE only ever
    -- touches the DB row - a PDF from an EARLIER run isn't part of the
    -- current job's file list, so nothing else would move it).
    DECLARE @Expired TABLE (FileName NVARCHAR(400));

    UPDATE dbo.tbl_Purchase_Tracker
       SET StatusID = @ManuallyUpdatedId,
           IsActive = 0,
           LastModifiedDatetime = GETDATE()
    OUTPUT inserted.FileName INTO @Expired
     WHERE StatusID IN (SELECT StatusId FROM @StaleIds)
       AND COALESCE(LastModifiedDatetime, CreatedDatetime) <= DATEADD(day, -@Days, GETDATE());

    SELECT FileName FROM @Expired;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_GetPendingSync
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_GetPendingSync
    IF OBJECT_ID('dbo.tbl_Purchase_Tracker') IS NULL
    BEGIN
        SELECT TOP 0 CAST(NULL AS INT) AS HeaderId,
                     CAST(NULL AS NVARCHAR(200)) AS BuyerOrderNo,
                     CAST(NULL AS NVARCHAR(1000)) AS SourceJson;
        RETURN;
    END
    SELECT pt.Purchase_Header_ID, pt.BuyerOrderNo, pt.SourceJson
    FROM dbo.tbl_Purchase_Tracker pt
    JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID
    WHERE s.StatusName = 'PENDING IN SF';
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_ReplaceReservation
    @HeaderId   INT,
    @Cols       NVARCHAR(MAX),   -- JSON array of reservation column names
    @Rows       NVARCHAR(MAX),   -- JSON array of {col: value}
    @StatusName NVARCHAR(150),
    @IsActive   BIT,
    @SyncedById INT,
    @BatchName  NVARCHAR(300) = NULL   -- pass the CURRENT run's batch to
                                        -- move a promoted record into it
                                        -- (resync_pending); NULL (the
                                        -- default) leaves BatchName as-is
                                        -- for callers outside a Start run
                                        -- (e.g. apply_manual_buyer_order)
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_ReplaceReservation @HeaderId=42, @Cols='["Serial No.","Nav_Item_No"]', @Rows='[{"Serial No.":"SN123","Nav_Item_No":"ITM-1001"}]', @StatusName='READY TO LOAD', @IsActive=1, @SyncedById=1, @BatchName='PIIPS_Batch_20260902_120000'

    IF OBJECT_ID('dbo.tbl_Reservation_Entry') IS NOT NULL
        DELETE FROM dbo.tbl_Reservation_Entry WHERE Purchase_Header_ID = @HeaderId;

    -- Internal var names avoid colliding (case-insensitively) with the
    -- @Cols / @Rows parameters.
    DECLARE @collist NVARCHAR(MAX), @withdef NVARCHAR(MAX), @sql NVARCHAR(MAX);
    SELECT @collist = STRING_AGG(QUOTENAME(c.name), N', '),
           @withdef = STRING_AGG(
               QUOTENAME(c.name) + N' NVARCHAR(MAX) ' +
               QUOTENAME(N'$."' + STRING_ESCAPE(c.name, 'json') + N'"', N''''),
               N', ')
    FROM OPENJSON(@Cols) j
    JOIN sys.columns c ON c.object_id = OBJECT_ID('dbo.tbl_Reservation_Entry')
                       AND c.name = j.value;

    IF @collist IS NOT NULL AND OBJECT_ID('dbo.tbl_Reservation_Entry') IS NOT NULL
    BEGIN
        SET @sql = N'INSERT INTO dbo.tbl_Reservation_Entry (' + @collist + N', [Purchase_Header_ID])
                     SELECT ' + @collist + N', @hid
                     FROM OPENJSON(@Rows) WITH (' + @withdef + N') s';
        EXEC sp_executesql @sql, N'@Rows NVARCHAR(MAX), @hid INT',
                           @Rows = @Rows, @hid = @HeaderId;
    END

    UPDATE dbo.tbl_Purchase_Tracker
       SET StatusID = (SELECT StatusId FROM dbo.tbl_status WHERE StatusName = @StatusName),
           IsActive = @IsActive,
           SyncedByID = @SyncedById,
           SyncedDatetime = GETDATE(),
           LastModifiedById = @SyncedById,
           LastModifiedDatetime = GETDATE(),
           BatchName = ISNULL(@BatchName, BatchName)
     WHERE Purchase_Header_ID = @HeaderId;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_StatusCounts
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_StatusCounts
    IF OBJECT_ID('dbo.tbl_Purchase_Tracker') IS NULL
    BEGIN
        SELECT TOP 0 CAST(NULL AS INT) AS StatusId,
                     CAST(NULL AS NVARCHAR(150)) AS StatusName,
                     CAST(0 AS INT) AS Cnt;
        RETURN;
    END
    -- Every status appears, even with a 0 count (for the bar chart).
    -- Ordered by DisplayOrder (a logical order re-synced from
    -- STATUS_VALUES on every startup - see its own DDL comment), not
    -- StatusId (an IDENTITY frozen at whenever each status was first
    -- seeded, so a status added later can never sort where it
    -- logically belongs by StatusId alone).
    -- NOLOCK: pure display (Dashboard tiles), never gates a write decision.
    SELECT s.StatusId, s.StatusName, COUNT(pt.Id) AS Cnt
    FROM dbo.tbl_status s WITH (NOLOCK)
    LEFT JOIN dbo.tbl_Purchase_Tracker pt WITH (NOLOCK)
           ON pt.StatusID = s.StatusId AND ISNULL(pt.IsDeleted, 0) = 0
    GROUP BY s.StatusId, s.StatusName, s.DisplayOrder
    ORDER BY ISNULL(s.DisplayOrder, s.StatusId);
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_CreateUser
    @UserName          NVARCHAR(100),
    @UserTypeID        INT,
    @PasswordHash      NVARCHAR(256),
    @Email             NVARCHAR(200) = NULL,
    @CreatedById       INT = NULL,
    @MustChangePassword BIT = 1,
    @FullName          NVARCHAR(200) = NULL
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_CreateUser @UserName='jsmith', @UserTypeID=1, @PasswordHash='pbkdf2_sha256$100000$abcd$ef01', @Email='jsmith@precisionit.co.in', @CreatedById=7
    -- @MustChangePassword defaults to 1 (the normal auto-generated-
    -- and-emailed-temp-password flow) - a Viewer account, whose
    -- password a Super Admin assigns directly as a persistent
    -- credential rather than a temp one, passes 0.
    -- @FullName is purely informational (not used for login/display
    -- elsewhere yet) and optional - a user created before this field
    -- existed, or without one entered, just has it NULL.
    IF EXISTS (SELECT 1 FROM dbo.tbl_user WHERE UserName = @UserName)
    BEGIN
        SELECT -1 AS Status;   -- already exists
        RETURN;
    END
    INSERT INTO dbo.tbl_user
        (UserName, UserTypeID, Password, Email, MustChangePassword, IsActive, CreatedById, CreatedDatetime, FullName)
    VALUES (@UserName, @UserTypeID, @PasswordHash, @Email, @MustChangePassword, 1, @CreatedById, GETDATE(), @FullName);
    SELECT 0 AS Status;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_ResetPassword
    @UserName     NVARCHAR(100),
    @PasswordHash NVARCHAR(256),
    @ForceChange  BIT = 0,
    @ModifiedById INT = NULL
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_ResetPassword @UserName='jsmith', @PasswordHash='pbkdf2_sha256$100000$abcd$ef01', @ForceChange=1, @ModifiedById=7
    UPDATE dbo.tbl_user
       SET Password = @PasswordHash,
           MustChangePassword = @ForceChange,
           LastModifiedById = @ModifiedById,
           LastModifiedDatetime = GETDATE()
     WHERE UserName = @UserName;
    SELECT @@ROWCOUNT AS Affected;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_SetUserActive
    @UserId       INT,
    @IsActive     BIT,
    @ModifiedById INT = NULL
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_SetUserActive @UserId=12, @IsActive=0, @ModifiedById=7
    UPDATE dbo.tbl_user
       SET IsActive = @IsActive,
           LastModifiedById = @ModifiedById,
           LastModifiedDatetime = GETDATE()
     WHERE UserId = @UserId;
    SELECT @@ROWCOUNT AS Affected;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_SetUserType
    @UserId       INT,
    @UserTypeID   INT,
    @ModifiedById INT = NULL
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_SetUserType @UserId=12, @UserTypeID=1, @ModifiedById=7
    UPDATE dbo.tbl_user
       SET UserTypeID = @UserTypeID,
           LastModifiedById = @ModifiedById,
           LastModifiedDatetime = GETDATE()
     WHERE UserId = @UserId;
    SELECT @@ROWCOUNT AS Affected;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_UpdateUser
    @UserId       INT,
    @FullName     NVARCHAR(200) = NULL,
    @Email        NVARCHAR(200) = NULL,
    @UserTypeID   INT,
    @PasswordHash NVARCHAR(256) = NULL,
    @ForceChange  BIT = 1,
    @ModifiedById INT = NULL
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_UpdateUser @UserId=12, @FullName='J Smith', @Email='jsmith@precisionit.co.in', @UserTypeID=1, @ModifiedById=7
    -- @PasswordHash NULL keeps the current password (and its
    -- MustChangePassword flag). UserName is the login id: never changed.
    UPDATE dbo.tbl_user
       SET FullName = @FullName,
           Email = @Email,
           UserTypeID = @UserTypeID,
           Password = ISNULL(@PasswordHash, Password),
           MustChangePassword = CASE WHEN @PasswordHash IS NULL THEN MustChangePassword ELSE @ForceChange END,
           LastModifiedById = @ModifiedById,
           LastModifiedDatetime = GETDATE()
     WHERE UserId = @UserId;
    SELECT @@ROWCOUNT AS Affected;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_GetMailSettings
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_GetMailSettings
    IF OBJECT_ID('dbo.tbl_MailSettings') IS NULL
    BEGIN
        SELECT TOP 0 CAST(NULL AS INT) AS SettingID,
                     CAST(NULL AS NVARCHAR(100)) AS UserName,
                     CAST(NULL AS NVARCHAR(200)) AS EmailID,
                     CAST(NULL AS NVARCHAR(500)) AS Password,
                     CAST(NULL AS NVARCHAR(200)) AS SMTPHost,
                     CAST(NULL AS INT) AS SMTPPort;
        RETURN;
    END
    SELECT TOP 1 SettingID, UserName, EmailID, Password, SMTPHost, SMTPPort
    FROM dbo.tbl_MailSettings
    ORDER BY SettingID;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_SaveMailSettings
    @SettingID     INT,
    @UserName      NVARCHAR(100),
    @EmailID       NVARCHAR(200),
    @PasswordEnc   NVARCHAR(500),
    @SMTPHost      NVARCHAR(200),
    @SMTPPort      INT
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_SaveMailSettings @SettingID=31, @UserName='SF APP', @EmailID='sfapp@precisionit.co.in', @PasswordEnc='enc:dpapi:...', @SMTPHost='mail.precisionit.co.in', @SMTPPort=587
    UPDATE dbo.tbl_MailSettings
       SET UserName = @UserName,
           EmailID  = @EmailID,
           Password = @PasswordEnc,
           SMTPHost = @SMTPHost,
           SMTPPort = @SMTPPort
     WHERE SettingID = @SettingID;
    SELECT @@ROWCOUNT AS Affected;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_LogInputFiles
    @Files         NVARCHAR(MAX),   -- [{"RelPath":..,"FileName":..}, ...]
    @InitiatedByID INT = NULL
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_LogInputFiles @Files='[{"RelPath":"SPR/Bosch/inv1.pdf","FileName":"inv1.pdf"}]', @InitiatedByID=7
    DECLARE @sid INT = (SELECT StatusId FROM dbo.tbl_status WHERE StatusName = 'INITIATED');
    INSERT INTO dbo.tbl_InputFile_Log
        (FileName, RelPath, InitiatedByID, InitiatedDatetime, StatusID)
    SELECT j.FileName, j.RelPath, @InitiatedByID, GETDATE(), @sid
    FROM OPENJSON(@Files)
         WITH (RelPath NVARCHAR(1000) '$.RelPath',
               FileName NVARCHAR(400) '$.FileName') j
    WHERE j.FileName IS NOT NULL;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_GetInitiators
    @Paths NVARCHAR(MAX)             -- JSON array of relative-path strings
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_GetInitiators @Paths='["SPR/Bosch/inv1.pdf","SPR/Bosch/inv2.pdf"]'
    IF OBJECT_ID('dbo.tbl_InputFile_Log') IS NULL
    BEGIN
        SELECT TOP 0 CAST(NULL AS NVARCHAR(1000)) AS RelPath,
                     CAST(NULL AS INT) AS InitiatedByID,
                     CAST(NULL AS DATETIME) AS InitiatedDatetime;
        RETURN;
    END
    ;WITH wanted AS (SELECT value AS RelPath FROM OPENJSON(@Paths)),
    ranked AS (
        SELECT l.RelPath, l.InitiatedByID, l.InitiatedDatetime,
               ROW_NUMBER() OVER (PARTITION BY l.RelPath
                                  ORDER BY l.InitiatedDatetime DESC, l.Id DESC) AS rn
        FROM dbo.tbl_InputFile_Log l
        JOIN wanted w ON w.RelPath = l.RelPath
    )
    SELECT RelPath, InitiatedByID, InitiatedDatetime FROM ranked WHERE rn = 1;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_GetInitiatedFiles
    @Paths NVARCHAR(MAX)             -- JSON array of relative-path strings
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_GetInitiatedFiles @Paths='["SPR/Bosch/inv1.pdf"]'
    IF OBJECT_ID('dbo.tbl_InputFile_Log') IS NULL
    BEGIN
        SELECT TOP 0 CAST(NULL AS NVARCHAR(1000)) AS RelPath,
                     CAST(NULL AS NVARCHAR(400)) AS FileName,
                     CAST(NULL AS INT) AS InitiatedByID,
                     CAST(NULL AS NVARCHAR(100)) AS InitiatedByName,
                     CAST(NULL AS DATETIME) AS InitiatedDatetime;
        RETURN;
    END
    ;WITH wanted AS (SELECT value AS RelPath FROM OPENJSON(@Paths)),
    ranked AS (
        SELECT l.RelPath, l.FileName, l.InitiatedByID, l.InitiatedDatetime, l.StatusID,
               s.StatusName, pt.IsDeleted,
               ROW_NUMBER() OVER (PARTITION BY l.RelPath
                                  ORDER BY l.InitiatedDatetime DESC, l.Id DESC) AS rn
        FROM dbo.tbl_InputFile_Log l
        JOIN wanted w ON w.RelPath = l.RelPath
        LEFT JOIN dbo.tbl_Purchase_Tracker pt ON pt.Purchase_Header_ID = l.Purchase_Header_ID
        LEFT JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID
    )
    -- StatusID = 0 means the file was reset (moved to New_Format) and may
    -- be uploaded again by anyone, so it is NOT treated as a duplicate.
    -- Same for a file whose linked invoice is currently in any of
    -- _REPROCESSABLE_STATUSES (Excluded/Pending In SF/New Template/
    -- Unsupported) - KEEP THIS LIST IN SYNC with database.
    -- _REPROCESSABLE_STATUSES. Re-uploading one of these is a deliberate
    -- correction (see processor.py/reprocess_reworkable_header), not a
    -- duplicate, so it must reach processing rather than being silently
    -- skipped here before it ever gets that far. DATA MISMATCH is
    -- deliberately excluded from this list - its fix path is Part
    -- Description Mapping, not a re-upload (see _REPROCESSABLE_STATUSES'
    -- own comment) - so a re-upload of one now IS treated as a duplicate.
    -- A soft-deleted invoice (IsDeleted=1 - see soft_delete_batch/
    -- soft_delete_all_batches) keeps whatever StatusID it had at the
    -- moment it was deleted (deletion never changes StatusID, only the
    -- IsDeleted flag) - so without this check, re-uploading the same
    -- file after deleting its batch would still be blocked as a
    -- duplicate of a status like COMPLETED/POSTED that was never meant
    -- to guard against this. A deleted invoice is gone from every other
    -- view already; re-uploading it must be allowed the same way File
    -- Explorer's own Deleted-tab retry already allows it.
    SELECT r.RelPath, r.FileName, r.InitiatedByID, u.UserName AS InitiatedByName,
           r.InitiatedDatetime
    FROM ranked r
    LEFT JOIN dbo.tbl_user u ON u.UserId = r.InitiatedByID
    WHERE r.rn = 1 AND ISNULL(r.StatusID, -1) <> 0
      AND ISNULL(r.IsDeleted, 0) = 0
      AND ISNULL(r.StatusName, '') NOT IN ('EXCLUDED', 'PENDING IN SF', 'NEW TEMPLATE', 'UNSUPPORTED',
                                            'G/L CODE DOESN''T EXIST');
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_ResetInputFiles
    @Paths NVARCHAR(MAX)             -- JSON array of relative-path strings
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_ResetInputFiles @Paths='["SPR/Bosch/inv1.pdf"]'
    IF OBJECT_ID('dbo.tbl_InputFile_Log') IS NULL RETURN;
    UPDATE l
       SET l.StatusID = 0
    FROM dbo.tbl_InputFile_Log l
    JOIN OPENJSON(@Paths) j ON j.value = l.RelPath;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_GetLatestInputLogByFileName
    @FileName NVARCHAR(400)
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_GetLatestInputLogByFileName @FileName='inv1.pdf'
    IF OBJECT_ID('dbo.tbl_InputFile_Log') IS NULL
    BEGIN
        SELECT TOP 0 CAST(NULL AS INT) AS Id, CAST(NULL AS NVARCHAR(1000)) AS RelPath,
                     CAST(NULL AS INT) AS Purchase_Header_ID, CAST(NULL AS INT) AS StatusID;
        RETURN;
    END
    SELECT TOP 1 Id, RelPath, Purchase_Header_ID, StatusID
    FROM dbo.tbl_InputFile_Log
    WHERE FileName = @FileName
    ORDER BY InitiatedDatetime DESC, Id DESC;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_MarkInputFileInitiated
    @Id INT
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_MarkInputFileInitiated @Id=42
    DECLARE @sid INT = (SELECT StatusId FROM dbo.tbl_status WHERE StatusName = 'INITIATED');
    UPDATE dbo.tbl_InputFile_Log
       SET StatusID = @sid, Purchase_Header_ID = NULL
     WHERE Id = @Id;
    SELECT @@ROWCOUNT AS Affected;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_GetSheetColumns
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_GetSheetColumns
    SELECT SheetName, ColumnName
    FROM dbo.tbl_SheetColumn WITH (NOLOCK)
    WHERE IsActive = 1
    ORDER BY SheetName, SortOrder, Id;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_GetFieldMapping
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_GetFieldMapping
    SELECT SheetName, ColumnName, JsonField
    FROM dbo.tbl_FieldMapping WITH (NOLOCK)
    WHERE IsActive = 1 AND JsonField IS NOT NULL AND JsonField <> '';
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_GetTemplates
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_GetTemplates
    -- Both active AND inactive templates - the Template screen now
    -- shows/toggles both instead of a one-way delete; anything that
    -- must only ever see ACTIVE templates (invoice processing itself)
    -- filters IsActive on the Python side, never relies on this
    -- proc excluding inactive rows.
    SELECT Id, TemplateKey, PONumberFormat, IsActive, AllowScannedPdfs
    FROM dbo.tbl_Template WITH (NOLOCK);

    SELECT sv.TemplateId, sv.SheetName, sv.ColumnName, sv.StaticValue
    FROM dbo.tbl_TemplateStaticValue sv WITH (NOLOCK)
    JOIN dbo.tbl_Template t WITH (NOLOCK) ON t.Id = sv.TemplateId
    WHERE sv.IsActive = 1;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_ListUserTypes
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_ListUserTypes
    IF OBJECT_ID('dbo.tbl_UserType') IS NULL
    BEGIN
        SELECT TOP 0 CAST(NULL AS INT) AS UserTypeId,
                     CAST(NULL AS NVARCHAR(100)) AS UserTypeName;
        RETURN;
    END
    SELECT UserTypeId, UserTypeName FROM dbo.tbl_UserType WITH (NOLOCK) ORDER BY UserTypeId;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_ListUsers
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_ListUsers
    SELECT u.UserId, u.UserName, u.UserTypeID, t.UserTypeName, u.IsActive,
           u.Email, u.FullName, u.MustChangePassword,
           u.CreatedById, u.CreatedDatetime,
           u.LastModifiedById, u.LastModifiedDatetime
    FROM dbo.tbl_user u WITH (NOLOCK)
    LEFT JOIN dbo.tbl_UserType t WITH (NOLOCK) ON u.UserTypeID = t.UserTypeId
    ORDER BY u.UserId;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_GetUserByName
    @UserName NVARCHAR(100)
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_GetUserByName @UserName='jsmith'
    SELECT u.UserId, u.UserName, u.UserTypeID, t.UserTypeName,
           u.Password, u.IsActive, u.Email, u.MustChangePassword
    FROM dbo.tbl_user u
    LEFT JOIN dbo.tbl_UserType t ON u.UserTypeID = t.UserTypeId
    WHERE u.UserName = @UserName;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_GetUserByEmail
    @Email NVARCHAR(200)
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_GetUserByEmail @Email='jsmith@precisionit.co.in'
    SELECT u.UserId, u.UserName, u.UserTypeID, t.UserTypeName,
           u.Password, u.IsActive, u.Email, u.MustChangePassword
    FROM dbo.tbl_user u
    LEFT JOIN dbo.tbl_UserType t ON u.UserTypeID = t.UserTypeId
    WHERE u.Email = @Email;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_GetUserRole
    @UserId INT
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_GetUserRole @UserId=12
    SELECT t.UserTypeName, u.IsActive
    FROM dbo.tbl_user u
    LEFT JOIN dbo.tbl_UserType t ON u.UserTypeID = t.UserTypeId
    WHERE u.UserId = @UserId;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_ListBatches
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_ListBatches
    -- Two result sets:
    --   1) one row per batch (created / total headers / exportable count);
    --   2) one row per (batch, status) with the tracker-row count for that
    --      status — the dashboard renders a column per status from this.
    IF OBJECT_ID('dbo.tbl_Purchase_Tracker') IS NULL
       OR COL_LENGTH('dbo.tbl_Purchase_Tracker', 'BatchName') IS NULL
    BEGIN
        SELECT TOP 0 CAST(NULL AS NVARCHAR(200)) AS BatchName,
                     CAST(NULL AS DATETIME) AS created,
                     CAST(0 AS INT) AS headers,
                     CAST(0 AS INT) AS exportable;
        SELECT TOP 0 CAST(NULL AS NVARCHAR(200)) AS BatchName,
                     CAST(0 AS INT) AS StatusId,
                     CAST(NULL AS NVARCHAR(150)) AS StatusName,
                     CAST(0 AS INT) AS Cnt;
        RETURN;
    END

    -- 1) Per-batch summary. `exportable` = invoices that would appear in
    -- the Excel (active AND not excluded); the UI hides Download when 0.
    -- Ordered by BatchName itself (newest first), not MIN(h.CreatedAt) -
    -- a header re-processed into an existing record (see
    -- database.reprocess_reworkable_header) deliberately keeps its
    -- original CreatedAt, so that column no longer reflects when the
    -- batch containing it was actually run. BatchName is always
    -- "PIIPS_Batch_YYYYMMDD_HHMMSS" (job.batch_name in processor.py),
    -- which sorts correctly as a plain string without that problem.
    SELECT pt.BatchName, MIN(h.CreatedAt) AS created, COUNT(*) AS headers,
           SUM(CASE WHEN pt.IsActive = 1 AND ISNULL(pt.IsExcluded, 0) = 0
                    THEN 1 ELSE 0 END) AS exportable
    FROM dbo.tbl_Purchase_Tracker pt
    JOIN dbo.tbl_Purchase_Header h ON h.Id = pt.Purchase_Header_ID
    WHERE pt.BatchName IS NOT NULL AND ISNULL(pt.IsDeleted, 0) = 0
    GROUP BY pt.BatchName
    ORDER BY pt.BatchName DESC;

    -- 2) Count of tracker rows per StatusID, per batch. Deliberately
    -- NOT filtered by IsActive - see invoices_by_batch()'s docstring
    -- for why (every non-terminal status sets IsActive=0, so filtering
    -- on it here would undercount exactly the statuses users most need
    -- an accurate count for).
    SELECT pt.BatchName, s.StatusId, s.StatusName, COUNT(*) AS Cnt
    FROM dbo.tbl_Purchase_Tracker pt
    LEFT JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID
    WHERE pt.BatchName IS NOT NULL AND ISNULL(pt.IsDeleted, 0) = 0
    GROUP BY pt.BatchName, s.StatusId, s.StatusName;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_GetProcessedInvoices
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_GetProcessedInvoices
    IF OBJECT_ID('dbo.tbl_Purchase_Header') IS NULL
    BEGIN
        SELECT TOP 0 CAST(NULL AS NVARCHAR(200)) AS InvoiceNo,
                     CAST(NULL AS NVARCHAR(200)) AS BatchName;
        RETURN;
    END
    -- InvoiceNo itself is guaranteed to exist (added in _MENU_TABLE_DDL
    -- before this procedure is ever created). Backfill it from the
    -- mapped 'Vendor Invoice No.' for rows saved before it existed.
    IF COL_LENGTH('dbo.tbl_Purchase_Header', 'Vendor Invoice No.') IS NOT NULL
        EXEC('UPDATE dbo.tbl_Purchase_Header SET InvoiceNo = [Vendor Invoice No.] '
           + 'WHERE InvoiceNo IS NULL AND [Vendor Invoice No.] IS NOT NULL');
    -- BatchName now lives on the tracker (informational for dedup).
    -- HeaderId/IsReprocessable let the caller re-process an invoice
    -- whose only existing record is in one of database.
    -- _REPROCESSABLE_STATUSES (Excluded/New Template/Unsupported -
    -- DATA MISMATCH deliberately excluded, see that constant's own
    -- comment), instead of flagging it as a duplicate (see database.
    -- get_processed_invoices/reprocess_reworkable_header) - KEEP THIS
    -- LIST IN SYNC with _REPROCESSABLE_STATUSES. Picks one
    -- representative header per invoice no. (MIN Id) since an invoice
    -- no. is expected to map to a single real header in practice.
    -- BuyerOrderNo and TemplateFormat both come from the tracker (fixed
    -- schema columns, always present) rather than the header's own
    -- optional, Excel-mapped columns (may not exist depending on field
    -- mapping) - together with InvoiceNo they form the match key.
    -- TemplateFormat stands in for "vendor" here (format detection is
    -- keyed on seller GSTIN, so one format = one vendor in practice):
    -- the same invoice/bill number must never repeat for the SAME
    -- vendor, but different vendors legitimately reuse small/sequential
    -- numbers (e.g. "1", "001") - without this, SERVICE/EXPENSES
    -- invoices (which always have a blank BuyerOrderNo - see
    -- processor.py) would wrongly collide across vendors on InvoiceNo
    -- alone.
    --
    -- A header currently at PENDING IN SF is excluded from this result
    -- entirely (not just flagged reprocessable=0) - unlike the others,
    -- that status is purely Service First's own timing (it hasn't
    -- received the reservation yet), not a problem worth merging fresh
    -- data onto THIS record for. Leaving it out of the map means a
    -- later re-upload of the same invoice finds no match at all and is
    -- processed as a genuinely new, independent invoice - own header,
    -- own batch, own Document No. once downloaded - while this
    -- original Pending In SF row is left exactly as it was, parked out
    -- of the way like an Excluded one.
    --
    -- A header whose tracker row is soft-deleted (IsDeleted = 1 - see
    -- database.soft_delete_batch/soft_delete_all_batches) is excluded
    -- from this result for the same reason as Pending In SF: a deleted
    -- invoice retried from File Explorer's "Deleted" tab must come back
    -- as a genuinely new, independent header, not get silently merged
    -- back onto (or flagged DUPLICATE against) the row that was just
    -- deleted.
    SELECT h.InvoiceNo, MIN(pt.BatchName) AS BatchName,
           MIN(h.Id) AS HeaderId,
           MAX(CASE WHEN s.StatusName IN (
                   'EXCLUDED', 'NEW TEMPLATE', 'UNSUPPORTED', 'G/L CODE DOESN''T EXIST'
               ) THEN 1 ELSE 0 END) AS IsReprocessable,
           MIN(pt.BuyerOrderNo) AS BuyerOrderNo,
           pt.TemplateFormat,
           MIN(pt.FileName) AS FileName
    FROM dbo.tbl_Purchase_Header h
    LEFT JOIN dbo.tbl_Purchase_Tracker pt ON pt.Purchase_Header_ID = h.Id
    LEFT JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID
    WHERE h.InvoiceNo IS NOT NULL AND h.InvoiceNo <> ''
      AND ISNULL(s.StatusName, '') <> 'PENDING IN SF'
      AND ISNULL(pt.IsDeleted, 0) = 0
    GROUP BY h.InvoiceNo, pt.TemplateFormat;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_FetchBatch
    @BatchName  NVARCHAR(200),
    @HeaderCols NVARCHAR(MAX),
    @LineCols   NVARCHAR(MAX),
    @ResCols    NVARCHAR(MAX)
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_FetchBatch @BatchName='PIIPS_Batch_20260722_101500', @HeaderCols='["InvoiceNo"]', @LineCols='["Description"]', @ResCols='["Serial No."]'
    DECLARE @sql NVARCHAR(MAX), @cols NVARCHAR(MAX);

    -- The batch's exportable headers: BatchName now lives on the tracker,
    -- only active, non-excluded invoices are exported, and — once an
    -- invoice has advanced past Ready to Load — it's already been
    -- finalized (see advance_status's Load step) and has nothing left
    -- to (re-)download, so it's excluded here too.
    DECLARE @idset NVARCHAR(600) =
        N'(SELECT pt.Purchase_Header_ID FROM dbo.tbl_Purchase_Tracker pt '
      + N'LEFT JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID '
      + N'WHERE pt.BatchName = @b AND pt.IsActive = 1 AND ISNULL(pt.IsExcluded, 0) = 0 '
      + N'AND ISNULL(s.StatusName, '''') NOT IN (''LOADED'', ''POSTED'', ''COMPLETED''))';

    -- Header
    IF OBJECT_ID('dbo.tbl_Purchase_Header') IS NULL
        SELECT TOP 0 CAST(NULL AS INT) AS _empty;
    ELSE
    BEGIN
        SELECT @cols = STRING_AGG(QUOTENAME(c.name), N', ')
        FROM OPENJSON(@HeaderCols) j
        JOIN sys.columns c ON c.object_id = OBJECT_ID('dbo.tbl_Purchase_Header')
                           AND c.name = j.value;
        IF @cols IS NULL
            SELECT TOP 0 CAST(NULL AS INT) AS _empty;
        ELSE
        BEGIN
            SET @sql = N'SELECT ' + @cols +
                       N' FROM dbo.tbl_Purchase_Header WHERE Id IN ' + @idset +
                       N' ORDER BY Id';
            EXEC sp_executesql @sql, N'@b NVARCHAR(200)', @b = @BatchName;
        END
    END

    -- Line
    IF OBJECT_ID('dbo.tbl_Purchase_Line') IS NULL
        SELECT TOP 0 CAST(NULL AS INT) AS _empty;
    ELSE
    BEGIN
        SELECT @cols = STRING_AGG(QUOTENAME(c.name), N', ')
        FROM OPENJSON(@LineCols) j
        JOIN sys.columns c ON c.object_id = OBJECT_ID('dbo.tbl_Purchase_Line')
                           AND c.name = j.value;
        IF @cols IS NULL
            SELECT TOP 0 CAST(NULL AS INT) AS _empty;
        ELSE
        BEGIN
            SET @sql = N'SELECT ' + @cols +
                N' FROM dbo.tbl_Purchase_Line WHERE Purchase_Header_ID IN ' + @idset +
                N' ORDER BY Purchase_Header_ID, Id';
            EXEC sp_executesql @sql, N'@b NVARCHAR(200)', @b = @BatchName;
        END
    END

    -- Reservation
    IF OBJECT_ID('dbo.tbl_Reservation_Entry') IS NULL
        SELECT TOP 0 CAST(NULL AS INT) AS _empty;
    ELSE
    BEGIN
        SELECT @cols = STRING_AGG(QUOTENAME(c.name), N', ')
        FROM OPENJSON(@ResCols) j
        JOIN sys.columns c ON c.object_id = OBJECT_ID('dbo.tbl_Reservation_Entry')
                           AND c.name = j.value;
        IF @cols IS NULL
            SELECT TOP 0 CAST(NULL AS INT) AS _empty;
        ELSE
        BEGIN
            SET @sql = N'SELECT ' + @cols +
                N' FROM dbo.tbl_Reservation_Entry WHERE Purchase_Header_ID IN ' + @idset +
                N' ORDER BY Purchase_Header_ID, Id';
            EXEC sp_executesql @sql, N'@b NVARCHAR(200)', @b = @BatchName;
        END
    END
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_FetchBatchAll
    @BatchName  NVARCHAR(200),
    @HeaderCols NVARCHAR(MAX),
    @LineCols   NVARCHAR(MAX),
    @ResCols    NVARCHAR(MAX)
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_FetchBatchAll @BatchName='PIIPS_Batch_20260722_101500', @HeaderCols='["InvoiceNo"]', @LineCols='["Description"]', @ResCols='["Serial No."]'
    DECLARE @sql NVARCHAR(MAX), @cols NVARCHAR(MAX);

    DECLARE @idset NVARCHAR(600) =
        N'(SELECT pt.Purchase_Header_ID FROM dbo.tbl_Purchase_Tracker pt '
      + N'LEFT JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID '
      + N'WHERE pt.BatchName = @b AND ISNULL(pt.IsExcluded, 0) = 0 '
      + N'AND ISNULL(s.StatusName, '''') <> ''NEW TEMPLATE'')';

    IF OBJECT_ID('dbo.tbl_Purchase_Header') IS NULL
        SELECT TOP 0 CAST(NULL AS INT) AS _empty;
    ELSE
    BEGIN
        SELECT @cols = STRING_AGG(QUOTENAME(c.name), N', ')
        FROM OPENJSON(@HeaderCols) j
        JOIN sys.columns c ON c.object_id = OBJECT_ID('dbo.tbl_Purchase_Header')
                           AND c.name = j.value;
        IF @cols IS NULL
            SELECT TOP 0 CAST(NULL AS INT) AS _empty;
        ELSE
        BEGIN
            SET @sql = N'SELECT ' + @cols +
                       N' FROM dbo.tbl_Purchase_Header WHERE Id IN ' + @idset +
                       N' ORDER BY Id';
            EXEC sp_executesql @sql, N'@b NVARCHAR(200)', @b = @BatchName;
        END
    END

    IF OBJECT_ID('dbo.tbl_Purchase_Line') IS NULL
        SELECT TOP 0 CAST(NULL AS INT) AS _empty;
    ELSE
    BEGIN
        SELECT @cols = STRING_AGG(QUOTENAME(c.name), N', ')
        FROM OPENJSON(@LineCols) j
        JOIN sys.columns c ON c.object_id = OBJECT_ID('dbo.tbl_Purchase_Line')
                           AND c.name = j.value;
        IF @cols IS NULL
            SELECT TOP 0 CAST(NULL AS INT) AS _empty;
        ELSE
        BEGIN
            SET @sql = N'SELECT ' + @cols +
                N' FROM dbo.tbl_Purchase_Line WHERE Purchase_Header_ID IN ' + @idset +
                N' ORDER BY Purchase_Header_ID, Id';
            EXEC sp_executesql @sql, N'@b NVARCHAR(200)', @b = @BatchName;
        END
    END

    IF OBJECT_ID('dbo.tbl_Reservation_Entry') IS NULL
        SELECT TOP 0 CAST(NULL AS INT) AS _empty;
    ELSE
    BEGIN
        SELECT @cols = STRING_AGG(QUOTENAME(c.name), N', ')
        FROM OPENJSON(@ResCols) j
        JOIN sys.columns c ON c.object_id = OBJECT_ID('dbo.tbl_Reservation_Entry')
                           AND c.name = j.value;
        IF @cols IS NULL
            SELECT TOP 0 CAST(NULL AS INT) AS _empty;
        ELSE
        BEGIN
            SET @sql = N'SELECT ' + @cols +
                N' FROM dbo.tbl_Reservation_Entry WHERE Purchase_Header_ID IN ' + @idset +
                N' ORDER BY Purchase_Header_ID, Id';
            EXEC sp_executesql @sql, N'@b NVARCHAR(200)', @b = @BatchName;
        END
    END
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_Report_BatchLoadedPosted
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_Report_BatchLoadedPosted
    -- Reports menu (Super Admin only, see REPORTS in database.py): one
    -- row per batch that has actually reached LOADED or further (not
    -- just Created/Downloaded - see the HAVING below), showing when it
    -- was loaded and the spread between its first and last Posted
    -- invoice. LoadedDatetime/PostedDatetime are stamped on the tracker
    -- row by _stamp_tracker only when an invoice transitions through
    -- that exact status via the Load/Post screens - an invoice
    -- processed before that stamping existed can still be missing
    -- LoadedDatetime even though it's genuinely Loaded (known gap, see
    -- the Dashboard discussion this report came out of), so this is the
    -- best available answer, not a guaranteed-exact one.
    IF OBJECT_ID('dbo.tbl_Purchase_Tracker') IS NULL OR OBJECT_ID('dbo.tbl_status') IS NULL
    BEGIN
        SELECT TOP 0 CAST(NULL AS NVARCHAR(200)) AS BatchName,
                     CAST(NULL AS DATE) AS BatchLoadedDate,
                     CAST(NULL AS DATE) AS FirstInvoicePostedDate,
                     CAST(NULL AS INT) AS DaysBetweenLoadedAndFirstPosted,
                     CAST(NULL AS DATE) AS LastInvoicePostedDate,
                     CAST(NULL AS INT) AS DaysBetweenFirstAndLastPosted,
                     CAST(NULL AS DATE) AS FirstInvoiceCompletedDate,
                     CAST(NULL AS DATE) AS LastInvoiceCompletedDate;
        RETURN;
    END

    SELECT
        pt.BatchName,
        CAST(MIN(pt.LoadedDatetime) AS DATE)                          AS BatchLoadedDate,
        CAST(MIN(pt.PostedDatetime) AS DATE)                          AS FirstInvoicePostedDate,
        DATEDIFF(DAY, MIN(pt.LoadedDatetime), MIN(pt.PostedDatetime))  AS DaysBetweenLoadedAndFirstPosted,
        CAST(MAX(pt.PostedDatetime) AS DATE)                          AS LastInvoicePostedDate,
        DATEDIFF(DAY, MIN(pt.PostedDatetime), MAX(pt.PostedDatetime)) AS DaysBetweenFirstAndLastPosted,
        CAST(MIN(pt.CompletedDatetime) AS DATE)                       AS FirstInvoiceCompletedDate,
        CAST(MAX(pt.CompletedDatetime) AS DATE)                       AS LastInvoiceCompletedDate
    FROM dbo.tbl_Purchase_Tracker pt
    JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID
    GROUP BY pt.BatchName
    HAVING SUM(CASE WHEN s.StatusName IN ('LOADED', 'POSTED', 'COMPLETED', 'REJECTED BY ACCOUNTS')
                    THEN 1 ELSE 0 END) > 0
    ORDER BY MIN(pt.LoadedDatetime) DESC;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
CREATE OR ALTER PROCEDURE dbo.usp_Report_InvoiceStageSLA
AS
BEGIN
    SET NOCOUNT ON;
    -- Sample: EXEC dbo.usp_Report_InvoiceStageSLA
    -- Reports menu (Super Admin only, see REPORTS in database.py):
    -- INVOICE-wise (not batch-wise - one row per Purchase_Header_ID),
    -- ONE COLUMN PER STAGE GROUP, not one column per field - each
    -- column's own value is a multi-line "Label: value" block combining
    -- everything for that group (Invoice Details / Created Details /
    -- Buyer Order Updated Details / Part Description Updated Details /
    -- Loaded Details / Posted Details / Completed Details), CHAR(13)+
    -- CHAR(10) between lines so Excel/the PDF export both render it as
    -- a wrapped multi-line cell instead of one huge flat row of
    -- columns. A blank sub-value shows as "Label: " (ISNULL to ''),
    -- never the literal word NULL. An invoice that hasn't reached a
    -- later stage yet just shows blank datetimes/day-counts in that
    -- group - not an error, just not there yet. Permanently-parked
    -- Manually Updated invoices are excluded outright (see the WHERE
    -- below) - they fell out of the normal Created->Completed pipeline
    -- for good, so showing them here would only pollute the day-gap
    -- figures with rows that can never actually finish it.
    -- Same known caveat as the batch report: *Datetime/*ByID are only
    -- stamped when an invoice transitioned through that exact status
    -- via the Load/Post/Complete screens (see _stamp_tracker) - one
    -- processed before that stamping existed can show a gap even
    -- though it genuinely reached that stage (confirmed via
    -- tbl_Audit_Event in such cases).
    IF OBJECT_ID('dbo.tbl_Purchase_Tracker') IS NULL OR OBJECT_ID('dbo.tbl_status') IS NULL
    BEGIN
        SELECT TOP 0
            CAST(NULL AS NVARCHAR(MAX)) AS InvoiceDetails,
            CAST(NULL AS NVARCHAR(MAX)) AS CreatedDetails,
            CAST(NULL AS NVARCHAR(MAX)) AS BuyerOrderUpdatedDetails,
            CAST(NULL AS NVARCHAR(MAX)) AS PartDescriptionUpdatedDetails,
            CAST(NULL AS NVARCHAR(MAX)) AS LoadedDetails,
            CAST(NULL AS NVARCHAR(MAX)) AS PostedDetails,
            CAST(NULL AS NVARCHAR(MAX)) AS CompletedDetails;
        RETURN;
    END

    -- Deferred name resolution means this plain static query is safe to
    -- CREATE even before tbl_Purchase_Header/tbl_Purchase_Line/tbl_User
    -- exist on a fresh deploy - SQL Server only resolves it at EXECUTE
    -- time, by which point the IF above has already returned early if
    -- tbl_Purchase_Tracker/tbl_status (checked there) are still
    -- missing - and those two never exist without the others already
    -- existing too. Unlike "No." (a per-template mapped column, see
    -- _hdr_col's use everywhere else in this file), InvoiceNo is a
    -- fixed column the app always writes directly - once the table
    -- exists, it exists. CONVERT(..., 120) gives a plain
    -- 'YYYY-MM-DD HH:MI:SS' string, no locale ambiguity.
    SELECT
        'Invoice No: ' + ISNULL(h.InvoiceNo, '') + CHAR(13) + CHAR(10) +
        'Batch Name: ' + ISNULL(pt.BatchName, '') + CHAR(13) + CHAR(10) +
        'File Name: ' + ISNULL(pt.FileName, '') + CHAR(13) + CHAR(10) +
        'Current Status: ' + ISNULL(s.StatusName, '')
            AS InvoiceDetails,

        'Created By: ' + ISNULL(uc.UserName, '') + CHAR(13) + CHAR(10) +
        'Created Datetime: ' + ISNULL(CONVERT(VARCHAR(19), pt.CreatedDatetime, 120), '')
            AS CreatedDetails,

        'Buyer Order Updated By: ' + ISNULL(ub.UserName, '') + CHAR(13) + CHAR(10) +
        'Buyer Order Updated Datetime: ' + ISNULL(CONVERT(VARCHAR(19), pt.BuyerOrderDatetime, 120), '') + CHAR(13) + CHAR(10) +
        'Source: ' + ISNULL(pt.BuyerOrderSource, '')
            AS BuyerOrderUpdatedDetails,

        'Part Description Updated By: ' + ISNULL(upd.UserName, '') + CHAR(13) + CHAR(10) +
        'Part Description Updated Datetime: ' + ISNULL(CONVERT(VARCHAR(19), pdu.UpdatedDatetime, 120), '')
            AS PartDescriptionUpdatedDetails,

        'Loaded By: ' + ISNULL(ul.UserName, '') + CHAR(13) + CHAR(10) +
        'Loaded Datetime: ' + ISNULL(CONVERT(VARCHAR(19), pt.LoadedDatetime, 120), '') + CHAR(13) + CHAR(10) +
        'Days Created to Loaded: ' + ISNULL(CAST(DATEDIFF(DAY, pt.CreatedDatetime, pt.LoadedDatetime) AS VARCHAR(10)), '')
            AS LoadedDetails,

        'Posted By: ' + ISNULL(up.UserName, '') + CHAR(13) + CHAR(10) +
        'Posted Datetime: ' + ISNULL(CONVERT(VARCHAR(19), pt.PostedDatetime, 120), '') + CHAR(13) + CHAR(10) +
        'Days Loaded to Posted: ' + ISNULL(CAST(DATEDIFF(DAY, pt.LoadedDatetime, pt.PostedDatetime) AS VARCHAR(10)), '')
            AS PostedDetails,

        'Completed By: ' + ISNULL(ue.UserName, '') + CHAR(13) + CHAR(10) +
        'Completed Datetime: ' + ISNULL(CONVERT(VARCHAR(19), pt.CompletedDatetime, 120), '') + CHAR(13) + CHAR(10) +
        'Days Posted to Completed: ' + ISNULL(CAST(DATEDIFF(DAY, pt.PostedDatetime, pt.CompletedDatetime) AS VARCHAR(10)), '') + CHAR(13) + CHAR(10) +
        'Days Created to Completed: ' + ISNULL(CAST(DATEDIFF(DAY, pt.CreatedDatetime, pt.CompletedDatetime) AS VARCHAR(10)), '')
            AS CompletedDetails
    FROM dbo.tbl_Purchase_Tracker pt
    JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID
    LEFT JOIN dbo.tbl_Purchase_Header h ON h.Id = pt.Purchase_Header_ID
    LEFT JOIN dbo.tbl_User uc ON uc.UserId = pt.CreatedById
    LEFT JOIN dbo.tbl_User ub ON ub.UserId = pt.BuyerOrderByID
    LEFT JOIN dbo.tbl_User ul ON ul.UserId = pt.LoadedByID
    LEFT JOIN dbo.tbl_User up ON up.UserId = pt.PostedByID
    LEFT JOIN dbo.tbl_User ue ON ue.UserId = pt.CompletedByID
    -- A Part Description correction is keyed per Purchase LINE (a
    -- single invoice can have several, each possibly updated at a
    -- different time/by a different person - see
    -- database.record_part_description_update) - the most recent one
    -- for this invoice is what's shown here, not an arbitrary line.
    OUTER APPLY (
        SELECT TOP 1 pl.PartDescriptionUpdatedByID AS UpdatedByID,
                     pl.PartDescriptionUpdatedDatetime AS UpdatedDatetime
        FROM dbo.tbl_Purchase_Line pl
        WHERE pl.Purchase_Header_ID = pt.Purchase_Header_ID
          AND pl.PartDescriptionUpdatedDatetime IS NOT NULL
        ORDER BY pl.PartDescriptionUpdatedDatetime DESC
    ) pdu
    LEFT JOIN dbo.tbl_User upd ON upd.UserId = pdu.UpdatedByID
    WHERE s.StatusName <> 'MANUALLY UPDATED'
    ORDER BY pt.CreatedDatetime DESC;
END
GO
IF @@TRANCOUNT = 0 SET NOEXEC ON;
GO
COMMIT TRANSACTION;
CREATE TABLE #piips_done (ok INT);
GO
SET NOEXEC OFF;
GO
IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION;
IF OBJECT_ID('tempdb..#piips_done') IS NOT NULL
BEGIN
    PRINT 'PIIPS update completed successfully.';
    DROP TABLE #piips_done;
END
ELSE
    PRINT '*** UPDATE CANCELLED - nothing was changed. See the FIRST error above. ***';
GO
