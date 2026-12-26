# =====================================================================
#  PIIPS  ->  LIVE  publish          (thin wrapper - logic in publish_common.ps1)
# =====================================================================
#  Live server : 10.0.1.218   code E:\Source\piips   IIS …:8010
#  Live DB     : PIIPS_LIVE @ 10.0.1.202
#
#  Preview (changes nothing):
#      powershell -ExecutionPolicy Bypass -File .\docs\Publish_Live.ps1
#  Publish for real (opens a browser progress view):
#      powershell -ExecutionPolicy Bypass -File .\docs\Publish_Live.ps1 -Execute
#
#  Data safety: DB is backed up then only an idempotent/additive schema
#  script runs; format_model.json and config.json and all data folders are
#  excluded from the copy. See publish_common.ps1 for the full pipeline.
# =====================================================================

[CmdletBinding()]
param(
    [switch]$Execute,
    [string]$Source    = "D:\WorkSpace\Projects\Python\PIIPS",
    [string]$Share     = "\\10.0.1.218\E$\Source\piips",
    [string]$LiveHost  = "10.0.1.218",
    [string]$LivePath  = "E:\Source\piips",
    [string]$SqlServer = "10.0.1.202",
    [string]$Database  = "PIIPS_LIVE",   # not -Db: 'db' is the alias of CmdletBinding's -Debug
    [string]$SqlUser   = "sa",
    [switch]$SqlTrusted,
    [string]$Service   = "PIIPS_Backend"
)

. (Join-Path $PSScriptRoot "publish_common.ps1")

Invoke-PiipsPublish @{
    Execute    = [bool]$Execute
    Env        = "LIVE"
    Source     = $Source
    Share      = $Share
    LiveHost   = $LiveHost
    LivePath   = $LivePath
    Service    = $Service
    DbBackup   = $true        # live: always back the DB up first
    RunSql     = $true        # live: run the one-time schema update (fixes the empty Template screen)
    SqlServer  = $SqlServer
    Db         = $Database
    SqlUser    = $SqlUser
    SqlTrusted = [bool]$SqlTrusted
}
