// Silent non-zero exit stub for retired WSL inbox stub (C:\Windows\System32\wsl.exe).
// Triggered via HKLM Image File Execution Options\wsl.exe (Debugger).
// Run D:\Codex\tools\wsl-guard\Disable-WslStubGuard.ps1 (as Administrator) before reinstalling WSL.
internal static class Program
{
    private static int Main()
    {
        return 1;
    }
}
