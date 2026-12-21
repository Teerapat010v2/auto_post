// GuruAuto.exe: opens start.cmd (minimized) from the folder this exe sits in. install.ps1 compiles it with csc.exe and the logo icon.
using System;
using System.Diagnostics;
using System.IO;
static class GuruAuto {
    static void Main() {
        string dir = AppDomain.CurrentDomain.BaseDirectory;
        if (!File.Exists(Path.Combine(dir, "start.cmd"))) return;
        Process.Start(new ProcessStartInfo("cmd.exe", "/c start.cmd") { WorkingDirectory = dir, WindowStyle = ProcessWindowStyle.Minimized, UseShellExecute = true });
    }
}
