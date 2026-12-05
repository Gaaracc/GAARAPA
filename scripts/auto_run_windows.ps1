param(
    [string]$Branch = "main",
    [int]$PollSeconds = 60,
    [int]$RestartBackoffSeconds = 10
)

$ErrorActionPreference = "Continue"
$env:PYTHONUTF8 = "1"
$env:PYTHONUNBUFFERED = "1"

$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$script:BotProc = $null

function Write-AutoLog {
    param([string]$Message)
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    Write-Host "[$ts] [AUTO-BOT] $Message"
}

function Stop-BotProcess {
    if ($null -ne $script:BotProc) {
        try {
            if (-not $script:BotProc.HasExited) {
                $pidToStop = $script:BotProc.Id
                Write-AutoLog "Stopping running bot process tree (PID=$pidToStop)..."
                & taskkill /PID $pidToStop /T /F 2>&1 | Out-Null
                Start-Sleep -Seconds 2
            }
        } catch {
            Write-AutoLog "Warning while stopping bot process: $_"
        }
        $script:BotProc = $null
    }
}

function Sync-DepsIfNeeded {
    param([bool]$Force = $false)
    $pyExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
    if ($Force -or (-not (Test-Path $pyExe))) {
        Write-AutoLog "Syncing Python dependencies via uv sync --frozen..."
        & uv sync --frozen
        if ($LASTEXITCODE -ne 0) {
            Write-AutoLog "uv sync --frozen exited with code $LASTEXITCODE; retrying uv sync..."
            & uv sync
        }
    }
}

function Start-BotProcess {
    Sync-DepsIfNeeded -Force $false
    $pyExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path $pyExe)) {
        Write-AutoLog "ERROR: .venv\Scripts\python.exe not found after uv sync."
        return
    }
    $headShort = (& git rev-parse --short HEAD 2>$null)
    if ($null -ne $headShort) { $headShort = $headShort.Trim() }
    Write-AutoLog "Starting PriceAction Bot (commit=$headShort)..."
    $script:BotProc = Start-Process `
        -FilePath $pyExe `
        -ArgumentList @("-m", "src.main") `
        -WorkingDirectory $RepoRoot `
        -NoNewWindow `
        -PassThru
    Write-AutoLog "Bot started (PID=$($script:BotProc.Id))."
}

function Update-FromRemote {
    & git fetch origin $Branch --quiet 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-AutoLog "git fetch origin/$Branch failed (transient network issue); will retry next cycle."
        return $false
    }

    $localSha = (& git rev-parse HEAD 2>$null)
    $remoteSha = (& git rev-parse "origin/$Branch" 2>$null)
    if ($null -eq $localSha -or $null -eq $remoteSha) {
        return $false
    }
    $localSha = $localSha.Trim()
    $remoteSha = $remoteSha.Trim()

    if ($localSha -eq $remoteSha) {
        return $false
    }

    $changedFiles = @(& git diff --name-only $localSha $remoteSha 2>$null)
    $depsChanged = $false
    foreach ($f in $changedFiles) {
        if ($f -eq "uv.lock" -or $f -eq "pyproject.toml") {
            $depsChanged = $true
            break
        }
    }

    $localShort = $localSha.Substring(0, [Math]::Min(7, $localSha.Length))
    $remoteShort = $remoteSha.Substring(0, [Math]::Min(7, $remoteSha.Length))
    Write-AutoLog "New commit detected on origin/$Branch ($localShort -> $remoteShort). Pulling update..."

    Stop-BotProcess

    # Preserve local tracked changes (e.g. config/watchlist.yaml edited via Telegram /watchlist)
    $dirtyTracked = (& git diff --name-only HEAD 2>$null)
    $stashed = $false
    if ($dirtyTracked) {
        Write-AutoLog "Stashing local tracked edits before pull..."
        & git stash push -m "auto-bot-local-state" 2>&1 | Out-Null
        if ($LASTEXITCODE -eq 0) {
            $stashed = $true
        }
    }

    & git pull --ff-only origin $Branch
    if ($LASTEXITCODE -ne 0) {
        Write-AutoLog "WARNING: git pull --ff-only failed (exit=$LASTEXITCODE). Keeping current commit."
    }

    if ($stashed) {
        & git stash pop 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0) {
            Write-AutoLog "WARNING: git stash pop had conflicts; local edits remain saved in git stash list."
        } else {
            Write-AutoLog "Restored local tracked edits cleanly."
        }
    }

    if ($depsChanged) {
        Sync-DepsIfNeeded -Force $true
    }
    return $true
}

Write-AutoLog "PriceAction Windows Auto-Pull & Restart Watcher started."
Write-AutoLog "Repo=$RepoRoot | Branch=origin/$Branch | Poll=${PollSeconds}s | Press Ctrl+C to stop."

try {
    $null = Update-FromRemote
    Start-BotProcess
    $lastPoll = Get-Date

    while ($true) {
        Start-Sleep -Seconds 2

        $now = Get-Date
        if (($now - $lastPoll).TotalSeconds -ge $PollSeconds) {
            $lastPoll = $now
            $updated = Update-FromRemote
            if ($updated) {
                Start-BotProcess
                continue
            }
        }

        if ($null -eq $script:BotProc -or $script:BotProc.HasExited) {
            $code = if ($null -ne $script:BotProc) { $script:BotProc.ExitCode } else { -1 }
            Write-AutoLog "Bot exited unexpectedly (exit=$code). Restarting in ${RestartBackoffSeconds}s..."
            $script:BotProc = $null
            Start-Sleep -Seconds $RestartBackoffSeconds
            Start-BotProcess
        }
    }
} finally {
    Write-AutoLog "Watcher shutting down..."
    Stop-BotProcess
    Write-AutoLog "Shutdown complete."
}
