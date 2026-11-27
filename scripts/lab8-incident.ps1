param(
    [string]$EnvFile = '.env',
    [ValidatePattern('^cityduma-lab8(?:-[a-z0-9-]+)?$')]
    [string]$Project = 'cityduma-lab8'
)

$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')

$compose = @('compose', '-p', $Project, '--env-file', $EnvFile, '-f', 'docker-compose.yml',
    '-f', 'compose.observability.yml')
$appUrl = 'http://localhost:8080'
$promUrl = 'http://localhost:9090'
$report = Join-Path 'reports' ('lab8-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))

function Invoke-Compose {
    & docker @compose @args
    if ($LASTEXITCODE -ne 0) { throw "Docker Compose failed ($LASTEXITCODE)" }
}

function Get-Metric([string]$Query) {
    $queryParameter = [uri]::EscapeDataString($Query)
    (Invoke-RestMethod "$promUrl/api/v1/query?query=$queryParameter" -TimeoutSec 5).data.result
}

function Wait-Metric([string]$Query, [int]$Count) {
    $deadline = (Get-Date).AddSeconds(60)
    do {
        if (@(Get-Metric $Query).Count -eq $Count) { return }
        Start-Sleep -Seconds 2
    } while ((Get-Date) -lt $deadline)
    throw "Expected $Count matching series: $Query"
}

function Save-State([string]$Name) {
    $state = [ordered]@{
        time = (Get-Date).ToString('o')
        version = Invoke-RestMethod "$appUrl/version" -TimeoutSec 5
        health = Invoke-RestMethod "$appUrl/health" -TimeoutSec 5
        replicas = @(Get-Metric 'up{job="cityduma"}')
        database = @(Get-Metric 'cityduma_database_up{job="cityduma"}')
        held_sessions = @(Get-Metric 'cityduma_held_sessions{job="cityduma"}')
        alerts = @(Get-Metric 'ALERTS{alertstate="firing"}')
    }
    $state | ConvertTo-Json -Depth 12 | Set-Content (Join-Path $report "$Name.json") -Encoding UTF8
}

New-Item -ItemType Directory -Path $report | Out-Null
Wait-Metric 'up{job="cityduma"} == 1' 2
Wait-Metric 'cityduma_database_up{job="cityduma"} == 1' 2
Save-State 'before-failure'

$since = (Get-Date).ToUniversalTime().ToString('o')
try {
    Invoke-Compose stop db
    Wait-Metric 'ALERTS{alertname="CityDumaDatabaseUnavailable",alertstate="firing"}' 2
    Wait-Metric 'up{job="cityduma"} == 1' 2
    try {
        Invoke-RestMethod "$appUrl/api/v1/deputies/" -TimeoutSec 8 | Out-Null
        throw 'Expected HTTP 500 while PostgreSQL is stopped'
    } catch {
        if ([int]$_.Exception.Response.StatusCode -ne 500) { throw }
    }
    Save-State 'failure'
    $logs = Invoke-Compose logs --no-color --no-log-prefix --since $since app1 app2
    $events = $logs | Select-String '"event": "database_unavailable"'
    if (!$events) { throw 'Database failure log event not found' }
    $events.Line | Set-Content (Join-Path $report 'database-errors.jsonl') -Encoding UTF8
} finally {
    Invoke-Compose start db
}

Wait-Metric 'cityduma_database_up{job="cityduma"} == 1' 2
Wait-Metric 'ALERTS{alertname="CityDumaDatabaseUnavailable",alertstate="firing"}' 0
Invoke-RestMethod "$appUrl/api/v1/deputies/" -TimeoutSec 8 | Out-Null
Save-State 'recovered'
Write-Output "Incident and recovery verified. Evidence: $report"
