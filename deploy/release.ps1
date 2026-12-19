<#
Build the image of the current git commit for the server (linux/arm64), push it to the
registry, and deploy it with the SSM command. The image tag is the commit, so commit first.

    aws login --profile drivemem
    $env:AWS_PROFILE = "drivemem"
    .\deploy\release.ps1

Needs Docker Desktop and the Terraform outputs of infra/base and infra/app.
#>
param([string]$Region = "eu-central-1", [int]$TimeoutSeconds = 600)

$ErrorActionPreference = "Stop"
# In a terminal window the AWS CLI shows long output in a pager and waits for a key press.
# AWS_PAGER = "" cannot turn that off here: Windows PowerShell deletes a variable set to "".
# So the one call that prints to the terminal passes --no-cli-pager.
Set-Location (Split-Path -Parent $PSScriptRoot)

function Invoke-Native([string]$What, [scriptblock]$Command) {
    $out = & $Command
    if ($LASTEXITCODE -ne 0) { throw "$What failed (exit code $LASTEXITCODE)" }
    return $out
}

# For checks that may fail: in Windows PowerShell 5.1 a redirected error line from a program
# stops the script when $ErrorActionPreference is "Stop".
function Get-NativeOrNull([scriptblock]$Command) {
    $ErrorActionPreference = "Continue"
    $out = & $Command 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    return $out
}

if (git status --porcelain) { throw "Commit first: the image is named after the git commit." }
$tag = Invoke-Native "git" { git rev-parse --short=12 HEAD }
function Get-Output([string]$Stack, [string]$Name) {
    Invoke-Native "terraform output $Name" { terraform "-chdir=infra/$Stack" output -raw $Name }
}
$repository = Get-Output "base" "repository_url"
$instance = Get-Output "app" "instance_id"
$document = Get-Output "app" "deploy_document"
$image = "${repository}:$tag"

# Tags cannot be overwritten in the registry: a commit that is already there is not built again.
$known = Get-NativeOrNull {
    aws ecr describe-images --region $Region --repository-name ($repository.Split("/")[-1]) `
        --image-ids "imageTag=$tag" --query "imageDetails[0].imageTags" --output text
}
if ($known) {
    Write-Host "== $image is already in the registry"
} else {
    Write-Host "== build and push $image"
    # The registry's login token (about 2,700 characters) does not fit the Windows credential
    # store (2,560 bytes), which "docker login" uses. So this run gets its own Docker settings
    # folder holding only that login, deleted at the end; the usual settings stay untouched.
    $registry = $repository.Split("/")[0]
    $engine = Invoke-Native "docker context" {
        docker context inspect --format "{{.Endpoints.docker.Host}}"
    }
    $token = Invoke-Native "ecr login" { aws ecr get-login-password --region $Region }
    $login = [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes("AWS:$token"))
    $dockerConfig = Join-Path ([IO.Path]::GetTempPath()) "drivemem-docker-$([guid]::NewGuid())"
    New-Item -ItemType Directory $dockerConfig | Out-Null
    try {
        @{ auths = @{ $registry = @{ auth = $login } } } | ConvertTo-Json -Depth 3 |
            Set-Content -Encoding ascii (Join-Path $dockerConfig "config.json")
        $env:DOCKER_CONFIG = $dockerConfig
        $env:DOCKER_HOST = $engine
        Invoke-Native "docker build" {
            docker buildx build --platform linux/arm64 --provenance=false --tag $image --push .
        }
    } finally {
        Remove-Item Env:DOCKER_CONFIG, Env:DOCKER_HOST -ErrorAction SilentlyContinue
        Remove-Item -Recurse -Force $dockerConfig
    }
}

Write-Host "== deploy $tag on $instance"
$commandId = Invoke-Native "ssm send-command" {
    aws ssm send-command --region $Region --document-name $document --instance-ids $instance `
        --parameters "ImageTag=$tag" --comment "deploy $tag" --query Command.CommandId --output text
}
$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
do {
    Start-Sleep -Seconds 5
    $status = Get-NativeOrNull {
        aws ssm get-command-invocation --region $Region --command-id $commandId `
            --instance-id $instance --query Status --output text
    }
} while ($status -in @("Pending", "InProgress", "Delayed", $null, "") -and (Get-Date) -lt $deadline)

aws ssm get-command-invocation --region $Region --command-id $commandId --instance-id $instance `
    --query "[StandardOutputContent, StandardErrorContent]" --output text --no-cli-pager
if ($status -ne "Success") { throw "Deploy ended with status '$status'." }
Write-Host "== deployed $tag"
