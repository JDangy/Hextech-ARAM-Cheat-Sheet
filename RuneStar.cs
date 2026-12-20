using System;
using System.ComponentModel;
using System.Diagnostics;

internal sealed partial class LeagueSkin {
    // GitHub handles sign-in and starring. The assistant never needs a login.
    internal static bool OpenRepository() {
        try {
            using (Process.Start(new ProcessStartInfo(ProjectUrl) { UseShellExecute = true })) { }
            return true;
        } catch (Win32Exception) {
            return false;
        } catch (InvalidOperationException) {
            return false;
        }
    }
}
