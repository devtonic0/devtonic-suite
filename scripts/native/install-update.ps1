# This file ships alongside the app. Run only after the host has checked the
# signed manifest. Wait for the executable and its DLLs to be released.
param(
    [Parameter(Mandatory, Position=0)][ValidateRange(1, 2147483647)][int]$ParentId,
    [Parameter(Mandatory, Position=1)][ValidatePattern('\A[A-Za-z]:\\[^:"<>|?*/\x00-\x1f]+\.exe\z')][string]$Package,
    [Parameter(Mandatory, Position=2)][ValidatePattern('\A[a-f0-9]{64}\z')][string]$Digest,
    [Parameter(Mandatory, Position=3)][ValidatePattern('\A[0-9]+\.[0-9]+\.[0-9]+(?:a[0-9]+)?\z')][string]$CurrentVersion,
    [Parameter(Position=4)][ValidatePattern('\A[0-9]+\.[0-9]+\.[0-9]+(?:a[0-9]+)?\z')][string]$RestartVersion
)
$ErrorActionPreference = 'Stop'
if ($Package -ne [IO.Path]::GetFullPath($Package)) { exit 1 }
$parent = Get-Process -Id $ParentId -ErrorAction SilentlyContinue
if ($parent -and !$parent.WaitForExit(60000)) { exit 1 }
# Acquire exclusive access before touching the installation. New Suite windows
# must be able to register here and will defer startup while this handle is held.
$lock = [IO.Path]::Combine($env:USERPROFILE, '.devtonic', 'windows.lock')
if (![IO.File]::Exists($lock)) { exit 1 }
$destination = $PSScriptRoot
$metadata = [IO.Path]::Combine($destination, 'build.json')
foreach ($path in @($Package, [IO.Path]::GetDirectoryName($Package), $destination, $metadata, $lock, [IO.Path]::GetDirectoryName($lock))) {
    if ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint) { exit 1 }
}
try {
    $lease = [IO.File]::Open($lock, 'Open', 'ReadWrite', 'None')
} catch { exit 1 }
# Hold a read-only share until CreateProcess has opened the exact file checked.
$stream = [IO.File]::OpenRead($Package)
try {
    if ((Get-FileHash -InputStream $stream -Algorithm SHA256).Hash -ne $Digest) { exit 1 }
    # The lease protects all editors. Also catch a copy of this interpreter
    # still initializing; unrelated inaccessible Python processes aren't Suite.
    foreach ($name in 'pythonw', 'python') {
        $exe = [IO.Path]::Combine($destination, 'python', $name + '.exe')
        foreach ($instance in [Diagnostics.Process]::GetProcessesByName($name)) {
            try { $image = $instance.MainModule.FileName } catch { continue }
            if ($image -eq $exe) { exit 1 }
        }
    }
    $build = ConvertFrom-Json -InputObject ([IO.File]::ReadAllText($metadata))
    if ($build.suite -isnot [string] -or $build.suite -cne $CurrentVersion) { exit 1 }
    $arguments = '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /NOCLOSEAPPLICATIONS /NORESTARTAPPLICATIONS /SP- /DIR="' + $destination + '"'
    $setup = Start-Process -FilePath $Package -ArgumentList $arguments -WorkingDirectory ([Environment]::SystemDirectory) -PassThru
} finally {
    $stream.Dispose()
}
$setup.WaitForExit()
if ($setup.ExitCode -ne 0) { exit $setup.ExitCode }
if ($RestartVersion) {
    # Match the per-user shortcut, not a command supplied by Setup or the UI.
    $python = [IO.Path]::Combine($destination, 'python')
    $interpreter = [IO.Path]::Combine($python, 'pythonw.exe')
    $entry = [IO.Path]::Combine($destination, 'launch.py')
    foreach ($path in @($destination, $metadata, $python, $interpreter, $entry)) {
        if ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint) { exit 1 }
    }
    $installed = ConvertFrom-Json -InputObject ([IO.File]::ReadAllText($metadata))
    if ($installed.suite -isnot [string] -or $installed.suite -cne $RestartVersion -or $installed.target -cne 'win32-x64') { exit 1 }
}
$lease.Dispose()
if ($RestartVersion) {
    Start-Process -FilePath $interpreter -ArgumentList ('-I -B "' + $entry + '"') -WorkingDirectory $destination
}
exit 0
