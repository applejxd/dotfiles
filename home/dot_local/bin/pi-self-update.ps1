# Windows 単体バイナリ版 pi.exe (%LOCALAPPDATA%\Programs\pi\current\pi.exe) の自己更新スクリプト。
# Pi 本体の `pi update --self` (T3 Code のワンクリック更新含む) から settings.json の
# `selfUpdateCommand` 経由で呼び出され、公式 GitHub Releases の zip と同梱 SHA256SUMS を
# 検証したうえで、起動中の pi.exe がロックされていても安全に差し替える。
# see docs/spec/cli-management.md#windows-の-pi

param(
  [string]$TargetVersion = "",
  [string]$ExpectedSha256 = "",
  [string]$InstallRoot = "",
  [string]$DownloadBaseUrl = "https://github.com/earendil-works/pi/releases/download",
  [string]$LatestApiUrl = "https://api.github.com/repos/earendil-works/pi/releases/latest",
  [string]$Arch = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Get-PiWindowsArch {
  param([string]$OverrideArch = "")
  if ($OverrideArch) {
    $norm = $OverrideArch.Trim().ToLowerInvariant()
    if ($norm -in @("x64", "arm64")) { return $norm }
    throw "Unsupported Windows architecture override for pi: $OverrideArch"
  }
  $arch = (Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment").PROCESSOR_ARCHITECTURE
  if ($arch -eq "AMD64") { return "x64" }
  if ($arch -eq "ARM64") { return "arm64" }
  throw "Unsupported Windows architecture for pi: $arch"
}

function Resolve-PiNormalizedVersion {
  param(
    [string]$RawVersion,
    [string]$LatestApiUrl
  )
  $candidate = if ($RawVersion) { $RawVersion.Trim() } else { "" }
  if (-not $candidate) {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $headers = @{ "User-Agent" = "dotfiles-pi-self-update" }
    $release = Invoke-RestMethod -UseBasicParsing -Uri $LatestApiUrl -Headers $headers
    $candidate = [string]$release.tag_name
  }
  if ($candidate -notmatch "^v?([0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?)$") {
    throw "Invalid Pi target version: $candidate"
  }
  return $Matches[1]
}

function Get-PiFileSha256 {
  # pwsh 7 親プロセス等から PSModulePath が混入しても失敗しないよう、
  # Microsoft.PowerShell.Utility (Get-FileHash) に依存せず .NET 標準 API で計算する。
  param([Parameter(Mandatory)][string]$Path)
  $sha = [System.Security.Cryptography.SHA256]::Create()
  $stream = [System.IO.File]::OpenRead($Path)
  try {
    $hashBytes = $sha.ComputeHash($stream)
    return ([System.BitConverter]::ToString($hashBytes) -replace "-", "").ToLowerInvariant()
  } finally {
    $stream.Dispose()
    $sha.Dispose()
  }
}

function Invoke-PiDownloadFile {
  param(
    [Parameter(Mandatory)][string]$Url,
    [Parameter(Mandatory)][string]$OutFile
  )
  [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
  $downloaded = $false
  $curlExe = Get-Command curl.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($curlExe) {
    $savedPref = $ErrorActionPreference
    try {
      $ErrorActionPreference = "Continue"
      & $curlExe.Path -fsSL -o $OutFile $Url 2>$null
      if ($LASTEXITCODE -eq 0 -and (Test-Path -LiteralPath $OutFile -PathType Leaf)) {
        $downloaded = $true
      }
    } finally {
      $ErrorActionPreference = $savedPref
    }
  }
  if (-not $downloaded) {
    $wc = New-Object System.Net.WebClient
    $wc.Headers.Add("User-Agent", "dotfiles-pi-self-update")
    try {
      $wc.DownloadFile($Url, $OutFile)
    } finally {
      $wc.Dispose()
    }
  }
}

function Resolve-PiExpectedSha256 {
  param(
    [string]$ExplicitSha256,
    [Parameter(Mandatory)][string]$ChecksumsPath,
    [Parameter(Mandatory)][string]$AssetName
  )
  if ($ExplicitSha256) {
    $norm = $ExplicitSha256.Trim().ToLowerInvariant()
    if ($norm -notmatch "^[0-9a-f]{64}$") {
      throw "Invalid ExpectedSha256: $ExplicitSha256"
    }
    return $norm
  }
  $pattern = "^([0-9a-fA-F]{64})\s+\*?" + [regex]::Escape($AssetName) + "$"
  foreach ($line in (Get-Content -LiteralPath $ChecksumsPath -Encoding Ascii)) {
    $trimmed = $line.Trim()
    if ($trimmed -match $pattern) {
      return $Matches[1].ToLowerInvariant()
    }
  }
  throw "SHA-256 entry for $AssetName was not found in SHA256SUMS"
}

function Invoke-PiSelfUpdate {
  param(
    [string]$TargetVersion = "",
    [string]$ExpectedSha256 = "",
    [string]$InstallRoot = "",
    [string]$DownloadBaseUrl = "https://github.com/earendil-works/pi/releases/download",
    [string]$LatestApiUrl = "https://api.github.com/repos/earendil-works/pi/releases/latest",
    [string]$Arch = ""
  )

  $version = Resolve-PiNormalizedVersion -RawVersion $TargetVersion -LatestApiUrl $LatestApiUrl
  $resolvedArch = Get-PiWindowsArch -OverrideArch $Arch
  $piRoot = if ($InstallRoot) { $InstallRoot } else { Join-Path $env:LOCALAPPDATA "Programs\pi" }
  $currentDir = Join-Path $piRoot "current"
  $currentExe = Join-Path $currentDir "pi.exe"
  $versionFile = Join-Path $currentDir ".pi-version"
  $assetName = "pi-windows-$resolvedArch.zip"
  $baseUrl = $DownloadBaseUrl.TrimEnd("/")
  $releaseBase = "$baseUrl/v$version"
  $zipUrl = "$releaseBase/$assetName"
  $sumsUrl = "$releaseBase/SHA256SUMS"

  $token = "$PID-$([DateTime]::UtcNow.Ticks)"
  $stageDir = Join-Path $piRoot "staging-$token"
  $zipPath = Join-Path $stageDir $assetName
  $sumsPath = Join-Path $stageDir "SHA256SUMS"
  $extractDir = Join-Path $stageDir "extract"
  New-Item -ItemType Directory -Force -Path $extractDir | Out-Null

  # 過去の退避残骸は使用中でないものだけベストエフォートで掃除する
  if (Test-Path -LiteralPath $piRoot -PathType Container) {
    Get-ChildItem -LiteralPath $piRoot -Directory -Filter "previous*" -ErrorAction SilentlyContinue | ForEach-Object {
      Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue
    }
  }
  if (Test-Path -LiteralPath $currentDir -PathType Container) {
    Get-ChildItem -LiteralPath $currentDir -File -Filter "pi.exe.old.*" -ErrorAction SilentlyContinue | ForEach-Object {
      Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue
    }
  }

  try {
    Write-Host "Downloading Pi v$version ($assetName)..."
    Invoke-PiDownloadFile -Url $zipUrl -OutFile $zipPath
    if (-not $ExpectedSha256) {
      Invoke-PiDownloadFile -Url $sumsUrl -OutFile $sumsPath
    }
    $expectedHash = Resolve-PiExpectedSha256 -ExplicitSha256 $ExpectedSha256 -ChecksumsPath $sumsPath -AssetName $assetName
    $actualHash = Get-PiFileSha256 -Path $zipPath
    if ($actualHash -ne $expectedHash) {
      throw "SHA-256 mismatch for ${assetName}: expected $expectedHash, got $actualHash"
    }

    $systemTar = Join-Path $env:SystemRoot "System32\tar.exe"
    if (Test-Path -LiteralPath $systemTar -PathType Leaf) {
      & $systemTar -xf $zipPath -C $extractDir
      if ($LASTEXITCODE -ne 0) { throw "tar.exe extraction failed: $LASTEXITCODE" }
    } else {
      Add-Type -AssemblyName System.IO.Compression.FileSystem
      [System.IO.Compression.ZipFile]::ExtractToDirectory($zipPath, $extractDir)
    }

    $foundExe = Get-ChildItem -LiteralPath $extractDir -Filter "pi.exe" -File -Recurse | Select-Object -First 1
    if (-not $foundExe) {
      throw "pi.exe was not found in $assetName"
    }
    $sourcePayloadDir = $foundExe.Directory.FullName

    # 展開済みバイナリを起動確認してから本番ディレクトリへ切り替える
    $savedPref = $ErrorActionPreference
    try {
      $ErrorActionPreference = "Continue"
      $stagedVersion = (& $foundExe.FullName --version 2>&1 | Out-String).Trim()
      $stagedExitCode = $LASTEXITCODE
    } finally {
      $ErrorActionPreference = $savedPref
    }
    if ($stagedExitCode -ne 0 -or $stagedVersion -notmatch [regex]::Escape($version)) {
      throw "Downloaded pi.exe verification failed (exit=$stagedExitCode, output=$stagedVersion)"
    }

    # 1) ディレクトリ単位の原子的リネームを優先する (実行中 pi.exe があっても通常は成功する)
    $prevDir = Join-Path $piRoot "previous-$token"
    $dirSwapped = $false
    if (Test-Path -LiteralPath $currentDir -PathType Container) {
      try {
        Move-Item -LiteralPath $currentDir -Destination $prevDir -Force -ErrorAction Stop
        $dirSwapped = $true
      } catch {
        $dirSwapped = $false
      }
    } else {
      $dirSwapped = $true
    }

    if ($dirSwapped) {
      try {
        $moved = $false
        for ($attempt = 1; $attempt -le 10; $attempt++) {
          try {
            Move-Item -LiteralPath $sourcePayloadDir -Destination $currentDir -Force -ErrorAction Stop
            $moved = $true
            break
          } catch {
            if ($attempt -eq 10) { throw }
            Start-Sleep -Milliseconds 300
          }
        }
        if (-not $moved) { throw "Failed to move extracted pi into $currentDir" }
        Set-Content -LiteralPath $versionFile -Value $version -Encoding Ascii
        $savedPref = $ErrorActionPreference
        try {
          $ErrorActionPreference = "Continue"
          $finalVersion = (& $currentExe --version 2>&1 | Out-String).Trim()
          $finalExitCode = $LASTEXITCODE
        } finally {
          $ErrorActionPreference = $savedPref
        }
        if ($finalExitCode -ne 0 -or $finalVersion -notmatch [regex]::Escape($version)) {
          throw "Updated pi.exe verification failed (exit=$finalExitCode, output=$finalVersion)"
        }
      } catch {
        if (Test-Path -LiteralPath $currentDir) {
          Remove-Item -LiteralPath $currentDir -Recurse -Force -ErrorAction SilentlyContinue
        }
        if (Test-Path -LiteralPath $prevDir) {
          Move-Item -LiteralPath $prevDir -Destination $currentDir -Force -ErrorAction SilentlyContinue
        }
        throw
      }
      if (Test-Path -LiteralPath $prevDir) {
        Remove-Item -LiteralPath $prevDir -Recurse -Force -ErrorAction SilentlyContinue
      }
    } else {
      # 2) current フォルダ自体にオープンハンドルがある場合は pi.exe 単体をリネームして差し替える
      $oldExe = Join-Path $currentDir "pi.exe.old.$token"
      $exeRenamed = $false
      try {
        if (Test-Path -LiteralPath $currentExe -PathType Leaf) {
          Move-Item -LiteralPath $currentExe -Destination $oldExe -Force -ErrorAction Stop
          $exeRenamed = $true
        }
        Copy-Item -LiteralPath $foundExe.FullName -Destination $currentExe -Force -ErrorAction Stop
        Get-ChildItem -LiteralPath $sourcePayloadDir -Force | Where-Object { $_.Name -ine "pi.exe" } | ForEach-Object {
          $destItem = Join-Path $currentDir $_.Name
          if ($_.PSIsContainer) {
            Copy-Item -LiteralPath $_.FullName -Destination $currentDir -Recurse -Force -ErrorAction SilentlyContinue
          } else {
            Copy-Item -LiteralPath $_.FullName -Destination $destItem -Force -ErrorAction SilentlyContinue
          }
        }
        Set-Content -LiteralPath $versionFile -Value $version -Encoding Ascii
        $savedPref = $ErrorActionPreference
        try {
          $ErrorActionPreference = "Continue"
          $finalVersion = (& $currentExe --version 2>&1 | Out-String).Trim()
          $finalExitCode = $LASTEXITCODE
        } finally {
          $ErrorActionPreference = $savedPref
        }
        if ($finalExitCode -ne 0 -or $finalVersion -notmatch [regex]::Escape($version)) {
          throw "Updated pi.exe verification failed (exit=$finalExitCode, output=$finalVersion)"
        }
      } catch {
        if ($exeRenamed -and (Test-Path -LiteralPath $oldExe -PathType Leaf)) {
          Remove-Item -LiteralPath $currentExe -Force -ErrorAction SilentlyContinue
          Move-Item -LiteralPath $oldExe -Destination $currentExe -Force -ErrorAction SilentlyContinue
        }
        throw
      }
      if ($exeRenamed -and (Test-Path -LiteralPath $oldExe -PathType Leaf)) {
        Remove-Item -LiteralPath $oldExe -Force -ErrorAction SilentlyContinue
      }
    }

    Write-Host "Updated standalone pi to v$version ($currentExe)."
  } finally {
    Remove-Item -LiteralPath $stageDir -Recurse -Force -ErrorAction SilentlyContinue
  }
}

if ($MyInvocation.InvocationName -ne ".") {
  Invoke-PiSelfUpdate `
    -TargetVersion $TargetVersion `
    -ExpectedSha256 $ExpectedSha256 `
    -InstallRoot $InstallRoot `
    -DownloadBaseUrl $DownloadBaseUrl `
    -LatestApiUrl $LatestApiUrl `
    -Arch $Arch
}
