<#
.SYNOPSIS
  VoiceOps AI developer commands for Windows (same targets as the Makefile).

.EXAMPLE
  ./scripts/dev.ps1 up
  ./scripts/dev.ps1 seed
  ./scripts/dev.ps1 scenario error_spike
#>
param(
  [Parameter(Position = 0)] [string] $Target = "help",
  [Parameter(Position = 1)] [string] $Name = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Invoke-Step([string] $Dir, [scriptblock] $Block) {
  Push-Location (Join-Path $Root $Dir)
  try { & $Block; if ($LASTEXITCODE -ne 0) { throw "Command failed with exit code $LASTEXITCODE" } }
  finally { Pop-Location }
}

switch ($Target) {
  "setup"       { Invoke-Step "apps/backend" { uv sync }; Invoke-Step "apps/web" { npm ci } }
  "up"          { docker compose up -d --build }
  "down"        { docker compose down }
  "reset"       { docker compose down -v }
  "migrate"     { docker compose run --rm migrate }
  "seed"        { docker compose run --rm sim seed --days 14 --calls-per-day 300 --seed 42 }
  "stream"      { docker compose run --rm sim stream --duration-minutes 10 }
  "scenario"    { if (-not $Name) { throw "Usage: ./scripts/dev.ps1 scenario <name>" }; docker compose run --rm sim scenario $Name }
  "logs"        { docker compose logs -f api worker }
  "ps"          { docker compose ps }
  "test"        { Invoke-Step "apps/backend" { uv run pytest }; Invoke-Step "apps/web" { npm test } }
  "lint"        { Invoke-Step "apps/backend" { uv run ruff check .; uv run ruff format --check . }; Invoke-Step "apps/web" { npm run lint } }
  "typecheck"   { Invoke-Step "apps/backend" { uv run mypy voiceops }; Invoke-Step "apps/web" { npm run typecheck } }
  "build"       { docker compose build }
  "e2e"         { Invoke-Step "apps/backend" { uv run python ../../tests/e2e/smoke.py } }
  "load"        { docker compose --profile load run --rm k6 }
  "screenshots" { Invoke-Step "apps/web" { node scripts/screenshots.mjs http://localhost:3000 } }
  "tf-validate" { Invoke-Step "infra/terraform" { terraform fmt -check -recursive; terraform init -backend=false -input=false; terraform validate } }
  default {
    @"
Targets: setup up down reset migrate seed stream scenario logs ps test lint typecheck build e2e load screenshots tf-validate
Example: ./scripts/dev.ps1 scenario error_spike
"@
  }
}
