<#
.SYNOPSIS
    方案 A：在 Windows E 盘一键安装 PostgreSQL 16 并初始化 trading_pa 数据库与读写/只读角色。
.DESCRIPTION
    1. 安装程序目录固定为 E:\PostgreSQL\16（仅安装 server + commandlinetools，跳过臃肿的 StackBuilder 与 pgAdmin）
    2. 数据目录固定为 E:\PostgreSQL\16\data（所有业务缓存与 Parquet 均位于 E:\WORK\PriceAction\data）
    3. 需以【管理员身份】在 PowerShell 中运行。
#>
param(
    [string]$InstallDir = "E:\PostgreSQL\16",
    [string]$DataDir    = "E:\PostgreSQL\16\data",
    [int]$Port          = 5432,
    [string]$SuperPw    = "",
    [string]$AppPw      = "",
    [string]$RoPw       = ""
)

$ErrorActionPreference = "Stop"

# 校验是否管理员权限运行
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $isAdmin) {
    throw "请右键 PowerShell 选择【以管理员身份运行】后再执行本脚本。"
}

if (-not $SuperPw) { $SuperPw = Read-Host "请输入 PostgreSQL 超级管理员 (postgres) 密码" }
if (-not $AppPw)   { $AppPw   = Read-Host "请输入业务读写账号 (pa_app) 密码" }
if (-not $RoPw)    { $RoPw    = Read-Host "请输入只读复盘账号 (pa_readonly) 密码" }

$psqlPath = Join-Path $InstallDir "bin\psql.exe"

if (-not (Test-Path $psqlPath)) {
    Write-Host "[1/3] 正在将 PostgreSQL 16 安装至 $InstallDir (数据目录: $DataDir)..." -ForegroundColor Cyan

    # EDB BitRock 安装器标准参数（注意：路径无空格无需内层双引号；使用 --disable-components 替代废弃参数）
    $argList = @(
        "--mode", "unattended",
        "--unattendedmodeui", "minimal",
        "--prefix", $InstallDir,
        "--datadir", $DataDir,
        "--superpassword", $SuperPw,
        "--serverport", "$Port",
        "--servicename", "postgresql-x64-16",
        "--disable-components", "stackbuilder,pgAdmin"
    )

    # 优先复用本地已下载的 winget 缓存安装包，避免重复下载 389 MB
    $cachedExe = Get-ChildItem -Path "$env:TEMP\WinGet" -Filter "postgresql-16*.exe" -Recurse -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1

    if ($cachedExe) {
        Write-Host "      复用本地缓存安装包: $($cachedExe.FullName)" -ForegroundColor Yellow
        $proc = Start-Process -FilePath $cachedExe.FullName -ArgumentList $argList -Wait -PassThru
        if ($proc.ExitCode -ne 0) {
            $logPath = Join-Path $env:TEMP "install-postgresql.log"
            if (Test-Path $logPath) {
                Write-Host "=== 安装日志尾部 ($logPath) ===" -ForegroundColor Red
                Get-Content $logPath -Tail 25
            }
            throw "EDB 安装器退出码: $($proc.ExitCode)"
        }
    } else {
        $overrideStr = $argList -join " "
        winget install --id PostgreSQL.PostgreSQL.16 --exact --accept-package-agreements --accept-source-agreements --override $overrideStr
    }

    if (-not (Test-Path $psqlPath)) {
        $logPath = Join-Path $env:TEMP "install-postgresql.log"
        if (Test-Path $logPath) {
            Write-Host "=== 安装日志尾部 ($logPath) ===" -ForegroundColor Red
            Get-Content $logPath -Tail 25
        }
        throw "安装后未在 $psqlPath 检测到 psql.exe。"
    }
} else {
    Write-Host "[1/3] 已检测到 $psqlPath，跳过安装步骤。" -ForegroundColor Green
}

Write-Host "[2/3] 正在初始化 trading_pa 数据库及 pa_app / pa_readonly 角色..." -ForegroundColor Cyan
$env:PGPASSWORD = $SuperPw
$sqlFile = Join-Path $PSScriptRoot "init_pg_roles.sql"
& $psqlPath -h 127.0.0.1 -p $Port -U postgres -v ON_ERROR_STOP=1 -v app_pw="$AppPw" -v ro_pw="$RoPw" -f $sqlFile
if ($LASTEXITCODE -ne 0) {
    $env:PGPASSWORD = ""
    throw "数据库角色初始化失败，psql 退出码: $LASTEXITCODE"
}
$env:PGPASSWORD = ""

Write-Host "[3/3] 全部完成！正在自动生成/提示 .env 配置：" -ForegroundColor Green
Write-Host "DATABASE_URL=postgresql+asyncpg://pa_app:$AppPw@127.0.0.1:$Port/trading_pa"
Write-Host "DATABASE_RO_URL=postgresql+asyncpg://pa_readonly:$RoPw@127.0.0.1:$Port/trading_pa"
Write-Host "DATA_DIR=E:/WORK/PriceAction/data"
