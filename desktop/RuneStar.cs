using System;
using System.ComponentModel;
using System.Diagnostics;

internal sealed partial class LeagueSkin {
    // GitHub handles sign-in and starring. The assistant never needs a login.
    internal static bool OpenRepository() { return OpenProjectPage(ProjectUrl); }
    // Never take a target URL or executable path from the remote manifest.
    internal static bool OpenRelease() { return OpenProjectPage(ProjectUrl + "/releases/latest"); }
    static bool OpenProjectPage(string url) {
        try {
            using (Process.Start(new ProcessStartInfo(url) { UseShellExecute = true })) { }
            return true;
        } catch (Win32Exception) {
            return false;
        } catch (InvalidOperationException) {
            return false;
        }
    }
}
