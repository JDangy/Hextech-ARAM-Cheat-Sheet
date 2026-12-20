using System;
using System.IO;
using System.Security;
using Microsoft.Win32;
using Windows.Data.Xml.Dom;
using Windows.UI.Notifications;

internal static class StartupNotification {
    internal const string AppId = "LOLHextechAssistant.Desktop";
    internal const string AppName = "海克斯符文助手";
    const string Protocol = "lolhextechassistant";

    internal static bool TryShow(string title, string body, string logoPath) {
        try {
            string logo = Path.GetFullPath(logoPath);
            if (!File.Exists(logo)) throw new FileNotFoundException("缺少通知图标", logo);
            Register(logo);
            return Show(title, body, logo);
        } catch (Exception error) {
            Program.Log("startup notification: " + error);
            return false;
        }
    }

    static void Register(string logo) {
        string exe = typeof(StartupNotification).Assembly.Location;
        using (RegistryKey identity = Registry.CurrentUser.CreateSubKey(@"Software\Classes\AppUserModelId\" + AppId)) {
            identity.SetValue("DisplayName", AppName);
            identity.SetValue("IconUri", logo);
            identity.SetValue("IconBackgroundColor", "transparent");
        }
        // A protocol click uses the normal single-instance launch path to open the
        // assistant. Only the fixed executable is run; the URI is never an argument.
        using (RegistryKey scheme = Registry.CurrentUser.CreateSubKey(@"Software\Classes\" + Protocol)) {
            scheme.SetValue(null, "URL:" + AppName);
            scheme.SetValue("URL Protocol", "");
            using (RegistryKey command = scheme.CreateSubKey(@"shell\open\command"))
                command.SetValue(null, "\"" + exe + "\"");
        }
    }

    static bool Show(string title, string body, string logo) {
        ToastNotifier notifier = ToastNotificationManager.CreateToastNotifier(AppId);
        // Windows creates the per-sender notification settings on the first Show.
        // A new AUMID can return ERROR_NOT_FOUND when Setting is queried before
        // that first submission. Show itself enforces the user's notification policy.
        var xml = new XmlDocument();
        xml.LoadXml("<toast activationType=\"protocol\" launch=\"" + Protocol + "://open\">" +
            "<visual><binding template=\"ToastGeneric\">" +
            "<text>" + SecurityElement.Escape(title) + "</text>" +
            "<text>" + SecurityElement.Escape(body) + "</text>" +
            "<image placement=\"appLogoOverride\" src=\"" + SecurityElement.Escape(new Uri(logo).AbsoluteUri) +
            "\"/></binding></visual></toast>");
        var toast = new ToastNotification(xml) {
            Tag = "startup",
            ExpirationTime = DateTimeOffset.Now.AddMinutes(10)
        };
        notifier.Show(toast);
        return true;
    }
}
