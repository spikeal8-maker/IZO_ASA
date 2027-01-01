[CmdletBinding()]
param(
    [Parameter(Position = 0, Mandatory = $true)]
    [ValidateSet("doctor", "start", "status", "scope-add", "finish", "main-guard", "context", "sandbox", "symbol", "env-up", "env-status", "env-down", "docker-dev-up", "docker-dev-down", "verify", "audit", "eval")]
    [string]$Command,
    [string]$Manifest = "",
    [string]$Path = "",
    [string]$Symbol = "",
    [string]$Reason = "",
    [string]$Ref = "",
    [switch]$Run,
    [ValidateSet("smoke")]
    [string]$Suite = "smoke",
    [string]$Domain = "",
    [ValidateSet("build", "probe", "run")]
    [string]$SandboxAction = "",
    [string]$SandboxCommand = "",
    [switch]$SandboxInteractive,
    [switch]$RecoverStale,
    [string]$WorktreePath = "",
    [string]$RepoRoot = "",
    [string]$ComfyUIEndpoint = "",
    [string]$OllamaEndpoint = "",
    [string]$QwenEndpoint = "",
    [string]$LocalLtxComfyUIEndpoint = "",
    [switch]$DockerProvidersEnabled,
    [string]$DockerProject = "",
    [string]$SourceSha = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Text.UTF8Encoding]::new($false)

function Resolve-DockerProviderEndpoint {
    param(
        [string]$Name,
        [string]$ParameterValue,
        [string]$EnvironmentName
    )
    $raw = $ParameterValue.Trim()
    if (-not $raw) {
        $raw = [Environment]::GetEnvironmentVariable($EnvironmentName, "Process")
    }
    if ([string]::IsNullOrWhiteSpace($raw)) {
        throw "DOCKER_DEV_PROVIDER_ENDPOINT_REQUIRED name=$Name"
    }
    $raw = $raw.Trim()
    $uri = $null
    if (-not [Uri]::TryCreate($raw, [UriKind]::Absolute, [ref]$uri)) {
        throw "DOCKER_DEV_PROVIDER_ENDPOINT_INVALID name=$Name"
    }
    if ($uri.Scheme -notin @("http", "https") -or -not $uri.Host -or $uri.UserInfo) {
        throw "DOCKER_DEV_PROVIDER_ENDPOINT_INVALID name=$Name"
    }
    if ($raw -notmatch '^(?i)https?://[^/?#]+:\d{1,5}(?:[/?#]|$)') {
        throw "DOCKER_DEV_PROVIDER_ENDPOINT_PORT_REQUIRED name=$Name"
    }
    $hostName = $uri.DnsSafeHost.TrimEnd(".").ToLowerInvariant()
    $ipAddress = $null
    $loopbackIp = [System.Net.IPAddress]::TryParse($hostName, [ref]$ipAddress) -and [System.Net.IPAddress]::IsLoopback($ipAddress)
    if ($hostName -eq "localhost" -or $loopbackIp) {
        throw "DOCKER_DEV_PROVIDER_ENDPOINT_LOOPBACK_FORBIDDEN name=$Name"
    }
    return $raw.TrimEnd("/")
}

if (-not $RepoRoot.Trim()) {
    $RepoRoot = Split-Path -Parent $PSScriptRoot
}
$RepoRoot = (Resolve-Path -LiteralPath $RepoRoot).Path

if ($Command -in @("docker-dev-up", "docker-dev-down")) {
    if (-not $DockerProject.Trim()) { throw "-DockerProject is required for Docker DEV lifecycle." }
    if ($DockerProject -cnotmatch "^[a-z0-9][a-z0-9_-]{2,62}$") {
        throw "-DockerProject must be a bounded lowercase Docker Compose project identity."
    }
    if ($SourceSha -cnotmatch "^[0-9a-f]{40}$") {
        throw "-SourceSha must be an exact lowercase 40-hex Git SHA."
    }
    $currentHead = (& git -C $RepoRoot rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0 -or $currentHead -cne $SourceSha) {
        throw "Docker DEV exact source mismatch."
    }
    if ($Command -eq "docker-dev-up") {
        $sourceStatus = @(& git -C $RepoRoot status --porcelain)
        if ($LASTEXITCODE -ne 0) {
            throw "DOCKER_DEV_SOURCE_STATUS_FAILED"
        }
        if ($sourceStatus.Count -ne 0) {
            throw "DOCKER_DEV_SOURCE_DIRTY"
        }
    }
    $composePath = Join-Path $RepoRoot "ops\docker\dev\compose.yml"
    if (-not (Test-Path -LiteralPath $composePath -PathType Leaf)) {
        throw "Docker DEV compose file is missing."
    }
    $explicitProviderParameter = @(
        @(
            $ComfyUIEndpoint,
            $OllamaEndpoint,
            $QwenEndpoint,
            $LocalLtxComfyUIEndpoint
        ) | Where-Object { $_.Trim() }
    )
    if ($Command -eq "docker-dev-up" -and -not $DockerProvidersEnabled -and $explicitProviderParameter.Count -gt 0) {
        throw "DOCKER_DEV_PROVIDER_MODE_REQUIRED"
    }

    $disabledProviderUrl = "http://127.0.0.1:1"
    $providerValues = @{
        IZO_DOCKER_COMFYUI_BASE_URL = $disabledProviderUrl
        IZO_DOCKER_OLLAMA_BASE_URL = $disabledProviderUrl
        IZO_DOCKER_QWEN_ASR_BASE_URL = $disabledProviderUrl
        IZO_DOCKER_LOCAL_LTX_COMFYUI_BASE_URL = $disabledProviderUrl
    }
    $dockerNetworkMode = if ($DockerProvidersEnabled) { "bridge" } else { "none" }
    if ($Command -eq "docker-dev-up" -and $DockerProvidersEnabled) {
        $providerValues.IZO_DOCKER_COMFYUI_BASE_URL = Resolve-DockerProviderEndpoint "comfyui" $ComfyUIEndpoint "COMFYUI_BASE_URL"
        $providerValues.IZO_DOCKER_OLLAMA_BASE_URL = Resolve-DockerProviderEndpoint "ollama" $OllamaEndpoint "OLLAMA_BASE_URL"
        $providerValues.IZO_DOCKER_QWEN_ASR_BASE_URL = Resolve-DockerProviderEndpoint "qwen" $QwenEndpoint "QWEN_ASR_BASE_URL"
        $providerValues.IZO_DOCKER_LOCAL_LTX_COMFYUI_BASE_URL = Resolve-DockerProviderEndpoint "local-ltx-comfyui" $LocalLtxComfyUIEndpoint "LOCAL_LTX_COMFYUI_BASE_URL"
    }

    $dockerCommand = Get-Command docker -ErrorAction Stop
    $previousSourceSha = $env:IZO_SOURCE_SHA
    $previousComposeProject = $env:IZO_COMPOSE_PROJECT
    $dockerEnvironmentNames = @(
        "IZO_DOCKER_NETWORK_MODE",
        "IZO_DOCKER_COMFYUI_BASE_URL",
        "IZO_DOCKER_OLLAMA_BASE_URL",
        "IZO_DOCKER_QWEN_ASR_BASE_URL",
        "IZO_DOCKER_LOCAL_LTX_COMFYUI_BASE_URL"
    )
    $previousDockerEnvironment = @{}
    foreach ($name in $dockerEnvironmentNames) {
        $previousDockerEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
    }
    try {
        $env:IZO_SOURCE_SHA = $SourceSha
        $env:IZO_COMPOSE_PROJECT = $DockerProject
        [Environment]::SetEnvironmentVariable("IZO_DOCKER_NETWORK_MODE", $dockerNetworkMode, "Process")
        foreach ($name in $providerValues.Keys) {
            [Environment]::SetEnvironmentVariable($name, $providerValues[$name], "Process")
        }
        $composeArguments = @(
            "--context", "desktop-linux",
            "compose",
            "--project-name", $DockerProject,
            "-f", $composePath
        )
        if ($Command -eq "docker-dev-up") {
            $composeArguments += @("up", "-d", "--build", "backend")
        } else {
            $composeArguments += @("down")
        }
        & $dockerCommand.Source @composeArguments
        exit $LASTEXITCODE
    } finally {
        $env:IZO_SOURCE_SHA = $previousSourceSha
        $env:IZO_COMPOSE_PROJECT = $previousComposeProject
        foreach ($name in $dockerEnvironmentNames) {
            [Environment]::SetEnvironmentVariable($name, $previousDockerEnvironment[$name], "Process")
        }
    }
}

$projectPython = Join-Path $RepoRoot "backend\.venv\Scripts\python.exe"
if (Test-Path -LiteralPath $projectPython -PathType Leaf) {
    $python = $projectPython
} else {
    $pythonCommand = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($null -eq $pythonCommand) {
        $pythonCommand = Get-Command python -ErrorAction Stop
    }
    $python = $pythonCommand.Source
}

if ($Command -eq "main-guard") {
    if (-not $Ref.Trim()) { throw "-Ref is required for agent main-guard." }
    Push-Location -LiteralPath $RepoRoot
    try {
        & $python -m tools.agent_system.main_guard check-target --ref $Ref
        exit $LASTEXITCODE
    } finally {
        Pop-Location
    }
}

if ($Command -eq "eval") {
    $evalArgs = @("-m", "tools.agent_system.eval", "--repo-root", $RepoRoot, "--suite", $Suite)
    if ($Path.Trim()) { $evalArgs += @("--path", $Path) }
    Push-Location -LiteralPath $RepoRoot
    try {
        & $python @evalArgs
        exit $LASTEXITCODE
    } finally {
        Pop-Location
    }
}

if ($Command -eq "audit") {
    $auditArgs = @("-m", "tools.agent_system.audit", "--repo-root", $RepoRoot)
    if ($Ref.Trim()) { $auditArgs += @("--base", $Ref) }
    if ($Path.Trim()) { $auditArgs += @("--output", $Path) }
    Push-Location -LiteralPath $RepoRoot
    try {
        & $python @auditArgs
        exit $LASTEXITCODE
    } finally {
        Pop-Location
    }
}

if ($Command -eq "verify") {
    Push-Location -LiteralPath $RepoRoot
    try {
        $verifyArgs = @("-m", "tools.agent_system.verify", "--repo-root", $RepoRoot)
        if ($Ref.Trim()) { $verifyArgs += @("--base", $Ref) }
        if ($Run) { $verifyArgs += "--run" }
        & $python @verifyArgs
        exit $LASTEXITCODE
    } finally {
        Pop-Location
    }
}

if ($Command -eq "context") {
    if (-not $Domain.Trim()) { throw "-Domain is required for agent context." }
    Push-Location -LiteralPath $RepoRoot
    try {
        & $python -m tools.agent_system.context --repo-root $RepoRoot --domain $Domain
        exit $LASTEXITCODE
    } finally {
        Pop-Location
    }
}

if ($Command -eq "symbol") {
    if (-not $Path.Trim()) { throw "-Path is required for agent symbol." }
    if (-not $Symbol.Trim()) { throw "-Symbol is required for agent symbol." }
    Push-Location -LiteralPath $RepoRoot
    try {
        & $python -m tools.agent_system.symbol --repo-root $RepoRoot --path $Path --symbol $Symbol
        exit $LASTEXITCODE
    } finally {
        Pop-Location
    }
}

if ($Command -eq "sandbox") {
    if (-not $SandboxAction.Trim()) { throw "-SandboxAction is required for agent sandbox." }
    $sandboxArguments = @("-m", "tools.agent_system.sandbox", "--repo-root", $RepoRoot, $SandboxAction)
    if ($SandboxAction -eq "run") {
        if ($SandboxCommand.Trim()) {
            $commandBytes = [Text.Encoding]::UTF8.GetBytes($SandboxCommand)
            $commandBase64 = [Convert]::ToBase64String($commandBytes)
            $sandboxArguments += @("--command-base64", $commandBase64)
        }
        if ($SandboxInteractive) { $sandboxArguments += "--interactive" }
    } elseif ($SandboxCommand.Trim() -or $SandboxInteractive) {
        throw "-SandboxCommand/-SandboxInteractive are valid only with -SandboxAction run."
    }
    Push-Location -LiteralPath $RepoRoot
    try {
        & $python @sandboxArguments
        exit $LASTEXITCODE
    } finally {
        Pop-Location
    }
}

if ($RecoverStale -and $Command -ne "env-down") {
    throw "-RecoverStale is valid only with agent env-down."
}
if (($ComfyUIEndpoint.Trim() -or $OllamaEndpoint.Trim() -or $QwenEndpoint.Trim()) -and $Command -ne "env-up") {
    throw "Provider endpoint overrides are valid only with agent env-up."
}

if ($Command -in @("env-up", "env-status", "env-down")) {
    $lifecycleCommand = switch ($Command) {
        "env-up" { "up" }
        "env-status" { "status" }
        "env-down" { "down" }
    }
    $lifecycleArguments = @(
        "-m", "tools.agent_system.env_lifecycle",
        "--repo-root", $RepoRoot,
        $lifecycleCommand
    )
    if ($Command -eq "env-down" -and $RecoverStale) {
        $lifecycleArguments += "--recover-stale"
    }
    Push-Location -LiteralPath $RepoRoot
    try {
        & $python @lifecycleArguments
        $lifecycleExit = $LASTEXITCODE
        if ($lifecycleExit -ne 0) {
            exit $lifecycleExit
        }
        if ($Command -eq "env-down") {
            & $python -m tools.agent_system.env_ready --repo-root $RepoRoot cleanup
            exit $LASTEXITCODE
        }
        if ($Command -ne "env-up") {
            exit 0
        }

        $readyArguments = @(
            "-m", "tools.agent_system.env_ready",
            "--repo-root", $RepoRoot,
            "prepare"
        )
        if ($ComfyUIEndpoint.Trim()) {
            $readyArguments += @("--comfyui-endpoint", $ComfyUIEndpoint)
        }
        if ($OllamaEndpoint.Trim()) {
            $readyArguments += @("--ollama-endpoint", $OllamaEndpoint)
        }
        if ($QwenEndpoint.Trim()) {
            $readyArguments += @("--qwen-endpoint", $QwenEndpoint)
        }
        $previousErrorActionPreference = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $readyOutput = @(& $python @readyArguments 2>&1)
            $readyExit = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $previousErrorActionPreference
        }
        if ($readyExit -ne 0) {
            $downArguments = @(
                "-m", "tools.agent_system.env_lifecycle",
                "--repo-root", $RepoRoot,
                "down"
            )
            try {
                & $python @downArguments | Out-Null
            } catch {
            }
            $readyCleanupArguments = @(
                "-m", "tools.agent_system.env_ready",
                "--repo-root", $RepoRoot,
                "cleanup"
            )
            try {
                & $python @readyCleanupArguments | Out-Null
            } catch {
            }
            foreach ($line in $readyOutput) {
                [Console]::Error.WriteLine([string]$line)
            }
            exit $readyExit
        }
        foreach ($line in $readyOutput) {
            Write-Output $line
        }
        exit 0
    } finally {
        Pop-Location
    }
}

if ($Command -eq "status") {
    Push-Location -LiteralPath $RepoRoot
    try {
        & $python -m tools.agent_system.package --repo-root $RepoRoot status
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        $ownership = Join-Path $RepoRoot ".runtime\agent\ownership.json"
        if (Test-Path -LiteralPath $ownership -PathType Leaf) {
            & $python -m tools.agent_system.env_lifecycle --repo-root $RepoRoot status
            exit $LASTEXITCODE
        }
        exit 0
    } finally {
        Pop-Location
    }
}

$arguments = @("-m", "tools.agent_system.package", "--repo-root", $RepoRoot, $Command)
switch ($Command) {
    "start" {
        if (-not $Manifest.Trim()) { throw "-Manifest is required for agent start." }
        $arguments += @("--manifest", $Manifest)
        if ($WorktreePath.Trim()) { $arguments += @("--worktree-path", $WorktreePath) }
    }
    "scope-add" {
        if (-not $Path.Trim()) { throw "-Path is required for agent scope-add." }
        if (-not $Reason.Trim()) { throw "-Reason is required for agent scope-add." }
        $arguments += @("--path", $Path, "--reason", $Reason)
    }
}
Push-Location -LiteralPath $RepoRoot
try {
    & $python @arguments
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
