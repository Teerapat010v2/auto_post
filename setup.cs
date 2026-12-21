// GuruAuto-Setup.exe: carries install.ps1 inside, writes it to a temp folder and runs it in this console. Built by build-setup.cmd.
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
static class Setup {
    static int Main() {
        bool pause = Environment.GetEnvironmentVariable("AIC_NOPAUSE") == null;
        string dir = Path.Combine(Path.GetTempPath(), "GuruAutoSetup-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(dir);
        string ps1 = Path.Combine(dir, "install.ps1");
        using (Stream r = Assembly.GetExecutingAssembly().GetManifestResourceStream("install.ps1"))
        using (FileStream f = File.Create(ps1)) r.CopyTo(f);
        int code = 1;
        try {
            var psi = new ProcessStartInfo("powershell.exe", "-NoProfile -ExecutionPolicy Bypass -File \"" + ps1 + "\"") { UseShellExecute = false };
            psi.EnvironmentVariables["AIC_NOPAUSE"] = "1";      // install.ps1 must not pause itself: we pause once below
            using (Process p = Process.Start(psi)) { p.WaitForExit(); code = p.ExitCode; }
        } finally { try { Directory.Delete(dir, true); } catch { } }
        if (pause) { Console.Write("\nPress Enter to close"); Console.ReadLine(); }
        return code;
    }
}
