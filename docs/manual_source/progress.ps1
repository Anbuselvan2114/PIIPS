$host.UI.RawUI.WindowTitle = "PIIPS manuals - taking fresh screenshots"
$f = Join-Path $PSScriptRoot "progress.txt"
while ($true) {
  $t = Get-Content $f -ErrorAction SilentlyContinue
  if ($t -and $t[0] -match '^(\d+)/(\d+)') {
    $pc = [int](100 * [int]$matches[1] / [int]$matches[2])
    Write-Progress -Activity "Screenshots for the manuals" -Status "$($t[0])  $($t[1])  ($pc%)" -PercentComplete $pc
    if ($t[1] -eq "Done") { Write-Host "Done - all screenshots taken."; Start-Sleep 8; break }
  }
  Start-Sleep 2
}
