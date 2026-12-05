<#
.SYNOPSIS
    PostgreSQL 16 logical backup script (stores compressed custom-format dumps on E:\WORK\PriceAction\data\backups).
.DESCRIPTION
    Reads PG connection details from environment variables or .env without printing secrets.
    Retains the latest 14 daily backups automatically.
#>

param(
    [string]$PgBinDir = "E:\PostgreSQL\16\bin",
    [string]$BackupDir = "E:\WORK\PriceAction\data\backups",
    [int]$RetainDays = 14
)

$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null

$pgDump = Join-Path $PgBinDir "pg_dump.exe"
if (-not (Test-Path $pgDump)) {
    throw "pg_dump.exe not found at $pgDump"
}

# Load DATABASE_URL from .env if PGPASSWORD not already set
if (-not $env:PGPASSWORD -and (Test-Path "E:\WORK\PriceAction\.env")) {
    Get-Content "E:\WORK\PriceAction\.env" | ForEach-Object {
        if ($_ -match '^DATABASE_URL=postgresql(?:\+asyncpg)?://([^:]+):([^@]+)@([^:]+):(\d+)/(.+)$') {
            $script:DbUser = $Matches[1]
            $env:PGPASSWORD = $Matches[2]
            $script:DbHost = $Matches[3]
            $script:DbPort = $Matches[4]
            $script:DbName = $Matches[5]
        }
    }
}

$DbUser = if ($script:DbUser) { $script:DbUser } else { "pa_app" }
$DbHost = if ($script:DbHost) { $script:DbHost } else { "127.0.0.1" }
$DbPort = if ($script:DbPort) { $script:DbPort } else { "5432" }
$DbName = if ($script:DbName) { $script:DbName } else { "trading_pa" }

$stamp = (Get-Date).ToUniversalTime().ToString("yyyyMMdd_HHmmss")
$outFile = Join-Path $BackupDir "trading_pa_${stamp}Z.dump"

& $pgDump -h $DbHost -p $DbPort -U $DbUser -d $DbName -Fc -f $outFile
if ($LASTEXITCODE -ne 0) {
    throw "pg_dump failed with exit code $LASTEXITCODE"
}

# Prune old backups beyond retention window
$cutoff = (Get-Date).AddDays(-$RetainDays)
Get-ChildItem -Path $BackupDir -Filter "trading_pa_*.dump" |
    Where-Object { $_.LastWriteTime -lt $cutoff } |
    Remove-Item -Force

Write-Output "PG16 backup completed: $outFile"
