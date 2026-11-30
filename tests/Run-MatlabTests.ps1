<#
.SYNOPSIS
Run the MATLAB tests (tests\matlab) in a MATLAB on a desktop of its own, with a log and a timeout.

.DESCRIPTION
Windows only; CI runs the same tests on Linux through tests\run_matlab_tests.m.

MATLAB (bin\matlab.exe -wait -batch) is started on a desktop that is never shown (Win32 CreateDesktop,
"caraslabdb_tests"), so the app windows the GUI tests open are drawn there and never come over your
windows or take the focus. -Visible runs it on your desktop instead, to watch. MATLAB keeps its
preferences in %LOCALAPPDATA%\caraslabdb\test-prefdir, never in yours.

With no test named, tests\run_matlab_tests.m runs everything. Otherwise each name is a test class,
optionally with a method pattern: TagGuiTests, VariableTests/project*, "TagGuiTests/projectEditor*".

The database tests are opt-in (see tests\matlab\LabScratchDb.m): they create and drop the scratch
database lab_mtest on a development server. -Admin names the login that may do so (it sets
CARASLABDB_MTEST_ADMIN for this run; its password comes from CARASLABDB_MTEST_ADMIN_PASSWORD or
pgpass). Without it, and without that variable, only the database-free tests run.

Nobody can answer a dialog on the hidden desktop. The run therefore has a timeout, and it watches for a
native dialog (window class #32770) of its processes: it then prints an ACTION NEEDED block, stops MATLAB
and exits 3. MATLAB itself refuses its blocking dialogs under -batch; that prints the block too.

Exit code: MATLAB's (0 = every test passed, 1 = a test failed or did not run), 3 = a dialog waited for a
person, 124 = killed at the timeout, 2 = usage.

.EXAMPLE
tests\Run-MatlabTests.ps1
tests\Run-MatlabTests.ps1 -Admin postgres
tests\Run-MatlabTests.ps1 -Admin postgres TagGuiTests/project* VariableTests/project*
tests\Run-MatlabTests.ps1 LabClientTests -Visible
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0, ValueFromRemainingArguments = $true)] [string[]] $Tests = @(),
    [switch] $Visible,
    [string] $Admin = '',
    [string] $PgBin = '',
    [ValidateRange(1, 600)] [int] $TimeoutMin = 30,
    [string] $MatlabRoot = '',
    [string] $LogDir = ''
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$appData = Join-Path $env:LOCALAPPDATA 'caraslabdb'
if (-not $LogDir) { $LogDir = Join-Path $appData 'test-logs' }
$prefDir = Join-Path $appData 'test-prefdir'
foreach ($d in @($LogDir, $prefDir)) { if (-not (Test-Path $d)) { New-Item -ItemType Directory -Force $d | Out-Null } }

function Find-MatlabRoot {
    $roots = @()
    if ($MatlabRoot) { $roots += $MatlabRoot }
    if ($env:CARASLABDB_MATLAB_ROOT) { $roots += $env:CARASLABDB_MATLAB_ROOT }
    $roots += (Join-Path $env:ProgramFiles 'MATLAB\R2025a')
    Get-ChildItem (Join-Path $env:ProgramFiles 'MATLAB') -Directory -Filter 'R20*' -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending | ForEach-Object { $roots += $_.FullName }
    foreach ($r in $roots) { if ($r -and (Test-Path (Join-Path $r 'bin\matlab.exe'))) { return $r } }
    throw "No MATLAB found (looked for bin\matlab.exe under -MatlabRoot, CARASLABDB_MATLAB_ROOT, $env:ProgramFiles\MATLAB\R20*)."
}

function Get-ProcessTree($rootId) {
    # the ids of process ROOTID and all its descendants
    $all = @(Get-CimInstance Win32_Process -Property ProcessId, ParentProcessId -ErrorAction SilentlyContinue)
    $ids = @([int]$rootId); $i = 0
    while ($i -lt $ids.Count) {
        foreach ($p in $all) { if ($p.ParentProcessId -eq $ids[$i] -and $ids -notcontains [int]$p.ProcessId) { $ids += [int]$p.ProcessId } }
        $i++
    }
    return [int[]]$ids
}

function Stop-MatlabTree($launcherId) {
    # the launcher (bin\matlab.exe), the MATLAB.exe it started and that one's windows
    $ids = Get-ProcessTree $launcherId
    [array]::Reverse($ids)
    foreach ($id in $ids) { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue }
}

function Show-ActionNeeded([string] $what, [string] $then) {
    $bar = '!' * 100
    Write-Host ''
    Write-Host $bar -ForegroundColor Yellow
    Write-Host '!!  ACTION NEEDED: a test is waiting for an answer from a person' -ForegroundColor Yellow
    Write-Host "!!  dialog:  $what" -ForegroundColor Yellow
    Write-Host "!!  $then" -ForegroundColor Yellow
    Write-Host '!!  A test should answer its own dialogs (a timer, or the uialert / uiconfirm doubles in' -ForegroundColor Yellow
    Write-Host '!!  tests\matlab\alertSpy); to see the window, run the same tests with -Visible.' -ForegroundColor Yellow
    Write-Host $bar -ForegroundColor Yellow
    Write-Host ''
}

# A process started on a desktop that is never shown: its windows (and its children's, which inherit the
# desktop) cannot come over the user's windows or take the focus. DialogWindows finds the native dialogs
# (class #32770: file pickers, message boxes) that given processes show, on that desktop or the user's.
$HiddenDesktopSource = @'
using System;
using System.Runtime.InteropServices;
using System.Text;

public class CarasLabTestDesktop {
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct STARTUPINFO {
        public int cb; public string lpReserved; public string lpDesktop; public string lpTitle;
        public int dwX, dwY, dwXSize, dwYSize, dwXCountChars, dwYCountChars, dwFillAttribute, dwFlags;
        public short wShowWindow, cbReserved2;
        public IntPtr lpReserved2, hStdInput, hStdOutput, hStdError;
    }
    [StructLayout(LayoutKind.Sequential)]
    struct PROCESS_INFORMATION { public IntPtr hProcess, hThread; public int dwProcessId, dwThreadId; }

    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern IntPtr CreateDesktop(string name, IntPtr device, IntPtr devmode, int flags, uint access, IntPtr sa);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool CreateProcess(string app, StringBuilder cmd, IntPtr pa, IntPtr ta, bool inherit,
        uint flags, IntPtr env, string dir, ref STARTUPINFO si, out PROCESS_INFORMATION pi);
    [DllImport("kernel32.dll")] static extern uint WaitForSingleObject(IntPtr h, uint ms);
    [DllImport("kernel32.dll")] static extern bool GetExitCodeProcess(IntPtr h, out uint code);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
    delegate bool EnumWindowsProc(IntPtr hwnd, IntPtr lParam);
    [DllImport("user32.dll")] static extern bool EnumDesktopWindows(IntPtr desk, EnumWindowsProc fn, IntPtr lParam);
    [DllImport("user32.dll")] static extern IntPtr GetThreadDesktop(uint threadId);
    [DllImport("kernel32.dll")] static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint pid);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr hwnd, StringBuilder s, int n);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr hwnd, StringBuilder s, int n);

    const uint GENERIC_ALL = 0x10000000, CREATE_NEW_CONSOLE = 0x10;
    const int STARTF_USESHOWWINDOW = 1; const short SW_HIDE = 0;
    static IntPtr desktop = IntPtr.Zero;   // held open for the life of this PowerShell

    IntPtr handle;
    public int Id { get; private set; }

    public static CarasLabTestDesktop Start(string desktopName, string commandLine) {
        if (desktop == IntPtr.Zero) {
            desktop = CreateDesktop(desktopName, IntPtr.Zero, IntPtr.Zero, 0, GENERIC_ALL, IntPtr.Zero);
            if (desktop == IntPtr.Zero) throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
        }
        var si = new STARTUPINFO();
        si.cb = Marshal.SizeOf(typeof(STARTUPINFO));
        si.lpDesktop = @"WinSta0\" + desktopName;
        si.dwFlags = STARTF_USESHOWWINDOW; si.wShowWindow = SW_HIDE;
        PROCESS_INFORMATION pi;
        if (!CreateProcess(null, new StringBuilder(commandLine), IntPtr.Zero, IntPtr.Zero, false,
                CREATE_NEW_CONSOLE, IntPtr.Zero, null, ref si, out pi))
            throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
        CloseHandle(pi.hThread);
        var p = new CarasLabTestDesktop();
        p.handle = pi.hProcess; p.Id = pi.dwProcessId;
        return p;
    }
    public bool HasExited { get { return WaitForSingleObject(handle, 0) == 0; } }
    public int ExitCode { get { uint c; GetExitCodeProcess(handle, out c); return unchecked((int)c); } }

    // the titles of the visible native dialogs of processes PIDS, on the hidden desktop or on the user's
    public static string[] DialogWindows(int[] pids, bool onHidden) {
        var found = new System.Collections.Generic.List<string>();
        IntPtr desk = onHidden ? desktop : GetThreadDesktop(GetCurrentThreadId());
        if (desk == IntPtr.Zero) return found.ToArray();
        var want = new System.Collections.Generic.HashSet<int>(pids);
        EnumDesktopWindows(desk, (hwnd, l) => {
            uint pid; GetWindowThreadProcessId(hwnd, out pid);
            if (!want.Contains((int)pid) || !IsWindowVisible(hwnd)) return true;
            var cls = new StringBuilder(64); GetClassName(hwnd, cls, cls.Capacity);
            if (cls.ToString() != "#32770") return true;
            var title = new StringBuilder(256); GetWindowText(hwnd, title, title.Capacity);
            found.Add(title.ToString());
            return true;
        }, IntPtr.Zero);
        return found.ToArray();
    }
}
'@
if (-not ('CarasLabTestDesktop' -as [type])) { Add-Type -TypeDefinition $HiddenDesktopSource -Language CSharp }

# ---- what to run ---------------------------------------------------------------------------------------
function ConvertTo-MatlabText([string] $s) { return "'" + $s.Replace("'", "''") + "'" }

$code = "cd(" + (ConvertTo-MatlabText $repo) + "); addpath(pwd); addpath('tests'); "
if ($Tests.Count -eq 0) {
    $code += 'run_matlab_tests'
} else {
    $code += 'r = matlab.unittest.TestResult.empty; '
    foreach ($t in $Tests) {
        $class, $method = $t -split '/', 2
        if ($class -notmatch '^[A-Za-z]\w*$' -or ($method -and $method -notmatch '^[\w*?]+$')) {
            Write-Host "Not a test name: '$t' (expected Class or Class/methodPattern)."; exit 2
        }
        $file = Join-Path $repo "tests\matlab\$class.m"
        if (-not (Test-Path $file)) { Write-Host "No test class tests\matlab\$class.m."; exit 2 }
        $call = "runtests(" + (ConvertTo-MatlabText $file)
        if ($method) { $call += ", 'ProcedureName', " + (ConvertTo-MatlabText $method) }
        $code += "r = [r, $call, 'OutputDetail', 'Detailed')]; "
    }
    $code += "disp(table(r)); assert(~isempty(r) && all([r.Passed]), 'Not every selected test passed (failed or not run).');"
}

# ---- environment of the run -------------------------------------------------------------------------------
$matlabRoot = Find-MatlabRoot
$exe = Join-Path $matlabRoot 'bin\matlab.exe'
$env:MATLAB_PREFDIR = $prefDir
if ($Admin) { $env:CARASLABDB_MTEST_ADMIN = $Admin }
if (-not $PgBin -and -not $env:CARASLABDB_MTEST_PGBIN -and -not (Get-Command psql -ErrorAction SilentlyContinue)) {
    $found = Get-ChildItem (Join-Path $env:ProgramFiles 'PostgreSQL') -Directory -ErrorAction SilentlyContinue |
        Sort-Object { [int]($_.Name -replace '\D', '0') } -Descending |
        Where-Object { Test-Path (Join-Path $_.FullName 'bin\psql.exe') } | Select-Object -First 1
    if ($found) { $PgBin = Join-Path $found.FullName 'bin' }
}
if ($PgBin) { $env:CARASLABDB_MTEST_PGBIN = $PgBin }

$log = Join-Path $LogDir ("matlab-tests-" + (Get-Date -Format 'yyyyMMdd-HHmmss') + "-$PID.log")
$argLine = "-wait -nosplash -logfile `"$log`" -batch `"$code`""
Write-Host "MATLAB:   $matlabRoot"
Write-Host ("Tests:    " + $(if ($Tests.Count) { $Tests -join ' ' } else { 'all (run_matlab_tests)' }))
Write-Host ("Database: " + $(if ($env:CARASLABDB_MTEST_ADMIN) { "scratch database as $($env:CARASLABDB_MTEST_ADMIN)" } else { 'none: database tests are skipped (-Admin <login> to include them)' }))
Write-Host ("Desktop:  " + $(if ($Visible) { 'yours (-Visible)' } else { 'hidden' }))
Write-Host "Log:      $log"

if ($Visible) {
    $proc = Start-Process -FilePath $exe -ArgumentList $argLine -PassThru -WindowStyle Hidden
} else {
    $proc = [CarasLabTestDesktop]::Start('caraslabdb_tests', "`"$exe`" $argLine")
}

# ---- follow the log; stop at the timeout or at a dialog nobody can answer ---------------------------------
$deadline = (Get-Date).AddMinutes($TimeoutMin)
$position = 0L
$refused = $false
function Write-NewLogText {
    if (-not (Test-Path $log)) { return }
    $fs = [System.IO.File]::Open($log, 'Open', 'Read', 'ReadWrite')
    try {
        if ($fs.Length -le $script:position) { return }
        [void]$fs.Seek($script:position, 'Begin')
        $reader = New-Object System.IO.StreamReader($fs)
        $text = $reader.ReadToEnd()
        $script:position = $fs.Length
    } finally { $fs.Dispose() }
    if ($text) {
        if ($text -match 'dialog boxes that block execution is not supported') { $script:refused = $true }
        Write-Host -NoNewline $text
    }
}

$exitCode = $null
while ($true) {
    Start-Sleep -Milliseconds 500
    Write-NewLogText
    if ($proc.HasExited) { break }
    $dialogs = @([CarasLabTestDesktop]::DialogWindows((Get-ProcessTree $proc.Id), (-not $Visible)))
    if ($dialogs.Count -gt 0 -and -not $Visible) {
        Stop-MatlabTree $proc.Id
        Write-NewLogText
        Show-ActionNeeded ('"' + ($dialogs -join '", "') + '"') 'Nobody can answer it on the hidden desktop, so this run was stopped (exit 3).'
        $exitCode = 3
        break
    }
    if ((Get-Date) -gt $deadline) {
        Stop-MatlabTree $proc.Id
        Write-NewLogText
        Write-Host "`nTIMEOUT: MATLAB was still running after $TimeoutMin min and was stopped (exit 124). Log: $log"
        $exitCode = 124
        break
    }
}
if ($null -eq $exitCode) {
    Start-Sleep -Milliseconds 300
    Write-NewLogText
    $exitCode = $proc.ExitCode
    if ($refused) {
        Show-ActionNeeded 'a blocking MATLAB dialog (questdlg, uiconfirm, uigetfile, ...)' 'Under -batch MATLAB cannot show it, so the test that opened it failed (exit 3).'
        $exitCode = 3
    }
}
Write-Host "`nExit code $exitCode. Log: $log"
exit $exitCode
