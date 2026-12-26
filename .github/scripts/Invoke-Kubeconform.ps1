#Requires -Version 7.4
<#
.SYNOPSIS
    Validate rendered manifests with kubeconform; wait and try again when a schema download fails.
.DESCRIPTION
    kubeconform reads its schemas from raw.githubusercontent.com, which now and then refuses
    GitHub's shared runners for a few minutes. kubeconform gives up within seconds and fails the
    check for an app the PR never touched. This script runs it again after a pause, but only when
    every error is a failed download: a manifest that breaks its schema fails at once. Schemas
    already downloaded are kept between the attempts. If the downloads still fail at the end, the
    check fails, so nothing passes unvalidated.
.EXAMPLE
    .github/scripts/Invoke-Kubeconform.ps1 -Path rendered -KubernetesVersion 1.36.0
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $Path,
    [Parameter(Mandatory)] [string] $KubernetesVersion,
    [string[]] $SchemaLocation = @(
        'default'
        'https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json'
    ),
    # Pause before each new attempt: 5 attempts over 5 minutes.
    [int[]] $RetryDelaySeconds = @(30, 60, 90, 120)
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false

$files = @((Get-ChildItem -Path $Path -Filter *.yaml -File).FullName)
if (-not $files) { throw "no rendered manifests in $Path" }

$cache = Join-Path ([IO.Path]::GetTempPath()) "kubeconform-$([guid]::NewGuid().ToString('N'))"
$null = New-Item -ItemType Directory -Path $cache
$kubeconformArgs = @(
    '-strict', '-summary', '-output', 'text'
    '-kubernetes-version', $KubernetesVersion
    '-ignore-missing-schemas'
    '-skip', 'CustomResourceDefinition'
    '-cache', $cache
    $SchemaLocation | ForEach-Object { '-schema-location', $_ }
)
# The two messages of kubeconform's HTTP loader for a download that failed. A 404 is not one of
# them: that means "no schema for this kind", which -ignore-missing-schemas skips.
$downloadError = 'failed downloading schema at |error while downloading schema at '

try {
    for ($attempt = 0; ; $attempt++) {
        $output = @(& kubeconform @kubeconformArgs @files 2>&1 | ForEach-Object { "$_" })
        $code = $LASTEXITCODE
        $other = @($output | Where-Object { $_ -notmatch $downloadError -and $_ -notmatch '^Summary: ' -and $_.Trim() })
        $downloads = @($output -match $downloadError)
        if ($code -eq 0 -or -not $downloads -or $other -or $attempt -ge $RetryDelaySeconds.Count) { break }
        $delay = $RetryDelaySeconds[$attempt]
        "$($downloads.Count) schema download(s) failed; trying again in $delay s (attempt $($attempt + 2) of $($RetryDelaySeconds.Count + 1))"
        Start-Sleep -Seconds $delay
    }
    $output
} finally {
    Remove-Item -LiteralPath $cache -Recurse -Force
}
exit $code
