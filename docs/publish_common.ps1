# =====================================================================
#  PIIPS publish - shared pipeline + browser progress view
# =====================================================================
#  ONE source of truth for BOTH environments. Publish_Live.ps1 and
#  Publish_UAT.ps1 are thin wrappers that set their own server/paths and
#  call Invoke-PiipsPublish here. When PIIPS changes the publish steps,
#  edit THIS file once and both environments stay in step.
#
#  During a real (-Execute) publish it opens a browser window that shows
#  each step in plain English with a live spinner, ticks and a progress
#  bar, so anyone watching can see exactly where the publish is.
# =====================================================================

# ---- browser progress view -----------------------------------------
$script:PBsteps = @()
$script:PBstate = @{}
$script:PBnote  = @{}
$script:PBfile  = ""
$script:PBtitle = ""
$script:PBstart = Get-Date

function Initialize-Progress([string]$title, [string[]]$steps) {
    $script:PBtitle = $title
    $script:PBsteps = $steps
    $script:PBstate = @{}
    $script:PBnote  = @{}
    $script:PBstart = Get-Date
    foreach ($s in $steps) { $script:PBstate[$s] = "pending"; $script:PBnote[$s] = "" }
    $script:PBfile = Join-Path $env:TEMP ("piips_publish_{0}.html" -f (Get-Date -Format "yyyyMMdd_HHmmss"))
    Write-ProgressHtml
    Start-Process $script:PBfile | Out-Null     # open in the default browser
}

# Plain-English yes/no. Accepts yes / y in any case (the person running this
# is not technical - never require an exact word like "YES").
function Read-YesNo([string]$question) {
    $a = Read-Host $question
    return ($a -match '^\s*(y|yes)\s*$')
}

function Set-Progress([string]$label, [string]$state, [string]$note = "") {
    if ($script:PBstate.ContainsKey($label)) { $script:PBstate[$label] = $state }
    if ($note) { $script:PBnote[$label] = $note }
    Write-ProgressHtml
}

function Write-ProgressHtml {
    $total = $script:PBsteps.Count
    $done  = (($script:PBstate.Values) | Where-Object { $_ -eq "done" }).Count
    $failed = (($script:PBstate.Values) | Where-Object { $_ -eq "failed" }).Count
    $pct = if ($total) { [int](($done / $total) * 100) } else { 0 }
    $running = (($script:PBstate.Values) | Where-Object { $_ -eq "running" }).Count -gt 0
    $overDone = ($done -eq $total)
    $refresh = if ($failed -gt 0 -or $overDone) { "" } else { '<meta http-equiv="refresh" content="1">' }

    if ($failed -gt 0)      { $banner = '<div class="banner fail">Publish stopped - a step failed. See the terminal window.</div>' }
    elseif ($overDone)      { $banner = '<div class="banner ok">Publish complete.</div>' }
    else                    { $banner = '<div class="banner run">Publishing - please wait...</div>' }

    $rows = ""
    $i = 0
    foreach ($s in $script:PBsteps) {
        $i++
        $st = $script:PBstate[$s]
        $note = [System.Web.HttpUtility]::HtmlEncode($script:PBnote[$s])
        switch ($st) {
            "done"    { $icon = '<span class="ic done">&#10003;</span>'; $cls = "done" }
            "running" { $icon = '<span class="ic spin"></span>';         $cls = "running" }
            "failed"  { $icon = '<span class="ic fail">&#10007;</span>'; $cls = "failed" }
            default   { $icon = '<span class="ic pend">' + $i + '</span>'; $cls = "pending" }
        }
        $label = [System.Web.HttpUtility]::HtmlEncode($s)
        $sub = if ($note) { "<div class='sub'>$note</div>" } else { "" }
        $rows += "<li class='$cls'>$icon<div class='txt'><div class='lbl'>$label</div>$sub</div></li>`n"
    }

    $elapsed = [int]((Get-Date) - $script:PBstart).TotalSeconds
    $title = [System.Web.HttpUtility]::HtmlEncode($script:PBtitle)

    $html = @"
<!DOCTYPE html>
<html><head><meta charset="utf-8">$refresh<title>$title</title>
<style>
  :root{color-scheme:dark}
  *{box-sizing:border-box}
  body{margin:0;background:#0f1419;color:#e6edf3;font:15px/1.5 "Segoe UI",system-ui,sans-serif;display:flex;justify-content:center;padding:40px 16px}
  .card{width:100%;max-width:620px;background:#161b22;border:1px solid #30363d;border-radius:14px;padding:28px 30px;box-shadow:0 8px 30px rgba(0,0,0,.4)}
  h1{margin:0 0 4px;font-size:20px;font-weight:600}
  .meta{color:#8b949e;font-size:13px;margin-bottom:18px}
  .bar{height:8px;background:#21262d;border-radius:6px;overflow:hidden;margin-bottom:6px}
  .fill{height:100%;background:linear-gradient(90deg,#1f6feb,#3fb950);width:$pct%;transition:width .4s ease}
  .pctline{color:#8b949e;font-size:12px;margin-bottom:18px;display:flex;justify-content:space-between}
  ul{list-style:none;margin:0;padding:0}
  li{display:flex;align-items:flex-start;gap:12px;padding:10px 8px;border-radius:8px}
  li.running{background:#1b2838}
  .txt{flex:1}
  .lbl{font-weight:500}
  li.pending .lbl{color:#8b949e}
  .sub{color:#8b949e;font-size:12.5px;margin-top:2px}
  .ic{flex:0 0 24px;height:24px;width:24px;border-radius:50%;display:inline-flex;align-items:center;justify-content:center;font-size:13px;font-weight:600}
  .ic.done{background:#238636;color:#fff}
  .ic.fail{background:#da3633;color:#fff}
  .ic.pend{background:#21262d;color:#8b949e}
  .ic.spin{border:3px solid #30363d;border-top-color:#3fb950;animation:sp .8s linear infinite}
  @keyframes sp{to{transform:rotate(360deg)}}
  .banner{margin-top:20px;padding:12px 14px;border-radius:8px;font-weight:500;text-align:center}
  .banner.run{background:#132132;color:#58a6ff}
  .banner.ok{background:#12261a;color:#3fb950}
  .banner.fail{background:#2b1414;color:#f85149}
</style></head>
<body><div class="card">
  <h1>$title</h1>
  <div class="meta">Live publish progress &bull; elapsed ${elapsed}s</div>
  <div class="bar"><div class="fill"></div></div>
  <div class="pctline"><span>$done of $total steps</span><span>$pct%</span></div>
  <ul>
$rows
  </ul>
  $banner
</div></body></html>
"@
    Set-Content -Path $script:PBfile -Value $html -Encoding UTF8
}

# ---- the pipeline (both environments) ------------------------------
function Invoke-PiipsPublish {
    param([hashtable]$c)   # keys: Execute, Env, Source, Share, LiveHost, LivePath,
                           # Service, DbBackup, RunSql, SqlServer, Db, SqlUser, SqlTrusted

    Add-Type -AssemblyName System.Web   # HtmlEncode
    $ErrorActionPreference = "Stop"
    $stamp   = Get-Date -Format "yyyyMMdd_HHmmss"
    $sqlFile = Join-Path $c.Source "sql\PIIPS_Live_OneTime_Update.sql"
    $envName = $c.Env
    $fmTag   = $envName.ToLower()

    # Plain locals for the remote script blocks: $using: is unreliable with
    # member access ($using:c.Service), so capture simple variables here.
    $remoteHost = $c.LiveHost
    $svc        = $c.Service
    $livePath   = $c.LivePath

    # Excluded from the copy. The data/runtime folders are belt-and-braces:
    # the copy does NOT use /PURGE (see below), so nothing on the server is
    # ever deleted - but listing them here also keeps them from being
    # needlessly re-copied, and protects them if /PURGE is ever added back.
    $xd = @("venv",".venv","__pycache__",".git",".claude","node_modules","logs","output",
            "New_Format","model_backups","old","announcement_media","sample_input","tools",
            "sandbox","manuals","Input","uploads","ORIGINAL_UPLOADS")
    $xf = @("config.json","format_model.json","PIIPS.sql","*.log","*.pyc")

    # pre-flight
    if (-not (Test-Path (Join-Path $c.Source "main.py")))                     { throw "Source not found: $($c.Source)" }
    if (-not (Test-Path (Join-Path $c.Source "frontend\dist\index.html")))    { throw "frontend\dist not built. Run 'npm run build' in frontend first." }
    if (-not (Test-Path $c.Share)) { Write-Warning "Cannot reach $($c.Share) - check the server/share is online." }
    if ($c.RunSql) {
        if (-not $c.SqlServer -or -not $c.Db) { throw "-RunSql needs -SqlServer and -Db." }
        if (-not (Test-Path $sqlFile))        { throw "Schema file missing: $sqlFile" }
    }

    # ---- DRY RUN (console only) ------------------------------------
    if (-not $c.Execute) {
        Write-Host "PIIPS -> $envName publish   [DRY RUN - no changes]" -ForegroundColor Yellow
        Write-Host "  source : $($c.Source)"
        Write-Host "  code   : $($c.Share)   (server $($c.LiveHost) : $($c.LivePath))"
        Write-Host "`nRobocopy preview - lists the files that WOULD be copied/updated." -ForegroundColor Cyan
        Write-Host "The real copy does NOT use /PURGE, so nothing on the server is ever deleted." -ForegroundColor Cyan
        robocopy "$($c.Source)" "$($c.Share)" /E /Z /R:3 /W:5 /L /XD $xd /XF $xf
        Write-Host "`nDry run complete. Re-run with  -Execute  to publish (opens a browser progress view)." -ForegroundColor Yellow
        return
    }

    # ---- SQL auth (prompt before the browser opens) ---------------
    $sqlAuth = $null
    if ($c.DbBackup -or $c.RunSql) {
        $sqlAuth = @("-S", $c.SqlServer)
        if ($c.SqlTrusted) {
            $sqlAuth += "-E"
        } else {
            $sec = Read-Host "Enter the password for the $envName database (ask IT if you are not sure)" -AsSecureString
            $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
            $env:SQLCMDPASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
            $sqlAuth += @("-U", $c.SqlUser)
        }
    }

    # build the plain-English step list for THIS run
    $S_DB   = "Back up the database"
    $S_FM   = "Back up trained formats (format_model.json)"
    $S_STOP = "Stop the application"
    $S_COPY = "Copy the updated application files"
    $S_PIP  = "Install Python packages"
    $S_SQL  = "Update the database schema"
    $S_GO   = "Start the application and check health"
    $steps = New-Object System.Collections.Generic.List[string]
    if ($c.DbBackup) { $steps.Add($S_DB) }
    $steps.Add($S_FM); $steps.Add($S_STOP); $steps.Add($S_COPY); $steps.Add($S_PIP)
    if ($c.RunSql) { $steps.Add($S_SQL) }
    $steps.Add($S_GO)

    Initialize-Progress "PIIPS - $envName publish" $steps

    try {
        # --- back up DB ---
        if ($c.DbBackup) {
            Set-Progress $S_DB "running" "Saving a full backup of $($c.Db) before anything changes..."
            $bak = "E:\Backups\PIIPS_${envName}_before_$stamp.bak"
            & sqlcmd @sqlAuth -b -Q "BACKUP DATABASE [$($c.Db)] TO DISK = N'$bak' WITH INIT, COMPRESSION, STATS = 5;"
            if ($LASTEXITCODE -ne 0) { throw "DB backup failed (sqlcmd exit $LASTEXITCODE)." }
            Set-Progress $S_DB "done" "Backed up to $bak on $($c.SqlServer)."
        }

        # --- back up format_model.json ---
        Set-Progress $S_FM "running" "Keeping this server's trained invoice formats safe..."
        $mbDir = Join-Path $c.Share "model_backups"
        New-Item -ItemType Directory $mbDir -Force | Out-Null
        $fm = Join-Path $c.Share "format_model.json"
        if (Test-Path $fm) {
            Copy-Item $fm (Join-Path $mbDir "format_model_${fmTag}_$stamp.json") -Force
            Set-Progress $S_FM "done" "Saved a dated copy; this file is not overwritten by the publish."
        } else {
            Set-Progress $S_FM "done" "No trained-formats file on the server yet - nothing to back up."
        }

        # --- stop service ---
        Set-Progress $S_STOP "running" "Stopping PIIPS so files can be replaced..."
        try {
            Invoke-Command -ComputerName $remoteHost -ScriptBlock { Stop-Service $using:svc -ErrorAction Stop }
            Set-Progress $S_STOP "done" "Application service stopped."
        } catch {
            Set-Progress $S_STOP "running" "Couldn't stop PIIPS from here - please stop it on the server, then answer in this window."
            Write-Warning "This machine could not stop PIIPS on the server by itself."
            Write-Host "On the $envName server, please stop PIIPS now. (A technical person can run: Stop-Service $($c.Service))" -ForegroundColor Yellow
            if (-not (Read-YesNo "Has PIIPS been stopped on the server? Type yes to carry on")) { throw "Stopped: PIIPS on the server was not stopped, so nothing was changed." }
            Set-Progress $S_STOP "done" "PIIPS stopped on the server."
        }

        # --- copy code (additive only - never deletes server data) ---
        Set-Progress $S_COPY "running" "Waiting for you to confirm the copy in the terminal window..."
        Write-Host "`nReady to copy the new PIIPS files to $envName." -ForegroundColor Yellow
        Write-Host "This only adds and updates program files. It does NOT delete anything." -ForegroundColor Yellow
        Write-Host "Your invoices, trained formats and settings are left exactly as they are." -ForegroundColor DarkGray
        if (-not (Read-YesNo "`nShall I copy the new files now? Type yes to go ahead")) { throw "Stopped before copying - nothing on the server was changed. (PIIPS is stopped; start it again if you need to.)" }
        Set-Progress $S_COPY "running" "Copying code and the built web app (data folders are left untouched)..."
        robocopy "$($c.Source)" "$($c.Share)" /E /Z /R:3 /W:5 /XD $xd /XF $xf
        if ($LASTEXITCODE -ge 8) { throw "robocopy failed (exit $LASTEXITCODE)." }
        Set-Progress $S_COPY "done" "Application files updated (nothing deleted on the server)."

        # --- pip ---
        Set-Progress $S_PIP "running" "Installing the Python packages this release needs..."
        try {
            Invoke-Command -ComputerName $remoteHost -ScriptBlock {
                & (Join-Path $using:livePath "venv\Scripts\pip.exe") install --no-deps pyspellchecker==0.9.1 psutil==7.2.2
            }
            Set-Progress $S_PIP "done" "Packages installed."
        } catch {
            Set-Progress $S_PIP "running" "Couldn't do this from here - a technical person needs to run one command on the server."
            Write-Warning "This machine could not install the packages on the server by itself."
            Write-Host "On the $envName server, run:  cd $($c.LivePath) ; .\venv\Scripts\pip install --no-deps pyspellchecker==0.9.1 psutil==7.2.2" -ForegroundColor Yellow
            Read-Host "Press Enter here once that has been done on the server"
            Set-Progress $S_PIP "done" "Packages installed."
        }

        # --- schema SQL ---
        if ($c.RunSql) {
            Set-Progress $S_SQL "running" "Applying the one-time schema update (safe to re-run, no data changed)..."
            & sqlcmd @sqlAuth -d $c.Db -b -i $sqlFile
            if ($LASTEXITCODE -ne 0) { throw "Schema SQL failed (sqlcmd exit $LASTEXITCODE)." }
            Set-Progress $S_SQL "done" "Schema updated - fixes the empty Template screen."
        }

        # --- start + health ---
        Set-Progress $S_GO "running" "Checking the app imports, then starting it..."
        try {
            $out = Invoke-Command -ComputerName $remoteHost -ScriptBlock {
                Set-Location $using:livePath
                & ".\venv\Scripts\python.exe" -c "import main; print('import OK')"
                if ($LASTEXITCODE -ne 0) { throw "import main failed - NOT starting the service." }
                Start-Service $using:svc
                Start-Sleep -Seconds 20
                $h = Invoke-RestMethod "http://127.0.0.1:8000/health"
                ($h | ConvertTo-Json -Compress)
            }
            Set-Progress $S_GO "done" "Application started. Health: $out"
        } catch {
            Set-Progress $S_GO "running" "Couldn't start it from here - a technical person needs to start PIIPS on the server."
            Write-Warning "This machine could not start PIIPS on the server by itself."
            Write-Host "On the $envName server, run:  cd $($c.LivePath) ; Start-Service $($c.Service)  (then open PIIPS to check it works)" -ForegroundColor Yellow
            Read-Host "Press Enter here once PIIPS is running again on the server"
            Set-Progress $S_GO "done" "PIIPS started on the server."
        }

        Write-Host "`n$envName PUBLISH COMPLETE." -ForegroundColor Green
    }
    catch {
        $cur = $script:PBsteps | Where-Object { $script:PBstate[$_] -eq "running" } | Select-Object -First 1
        if ($cur) { Set-Progress $cur "failed" $_.Exception.Message }
        Write-Host "`nPUBLISH FAILED: $($_.Exception.Message)" -ForegroundColor Red
        throw
    }
    finally {
        Remove-Item Env:\SQLCMDPASSWORD -ErrorAction SilentlyContinue   # never persist the password
    }
}
