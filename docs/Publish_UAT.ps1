# =====================================================================
#  PIIPS  ->  UAT  publish           (thin wrapper - logic in publish_common.ps1)
# =====================================================================
#  UAT server : 10.0.1.210   code E:\PIIPS_Application   IIS …:8080
#
#  Preview (changes nothing):
#      powershell -ExecutionPolicy Bypass -File .\docs\Publish_UAT.ps1
#  Publish for real (opens a browser progress view):
#      powershell -ExecutionPolicy Bypass -File .\docs\Publish_UAT.ps1 -Execute
#  Publish AND run the one-time schema SQL as well:
#      ... -Execute -RunSql -SqlServer <uat-sql-host> -Db <uat-db>
#
#  By default UAT does NOT run the explicit schema SQL - the schema realigns
#  itself on service start (ensure_full_schema, additive). format_model.json,
#  config.json and all data folders are excluded from the copy either way.
# =====================================================================

[CmdletBinding()]
param(
    [switch]$Execute,
    [string]$Source    = "D:\WorkSpace\Projects\Python\PIIPS",
    [string]$Share     = "\\10.0.1.210\E$\PIIPS_Application",
    [string]$LiveHost  = "10.0.1.210",
    [string]$LivePath  = "E:\PIIPS_Application",
    [string]$Service   = "PIIPS_Backend",
    [switch]$RunSql,
    [string]$SqlServer,
    [string]$Database,                   # not -Db: 'db' is the alias of CmdletBinding's -Debug
    [string]$SqlUser   = "sa",
    [switch]$SqlTrusted
)

. (Join-Path $PSScriptRoot "publish_common.ps1")

Invoke-PiipsPublish @{
    Execute    = [bool]$Execute
    Env        = "UAT"
    Source     = $Source
    Share      = $Share
    LiveHost   = $LiveHost
    LivePath   = $LivePath
    Service    = $Service
    DbBackup   = $false       # UAT is a test environment
    RunSql     = [bool]$RunSql
    SqlServer  = $SqlServer
    Db         = $Database
    SqlUser    = $SqlUser
    SqlTrusted = [bool]$SqlTrusted
}
