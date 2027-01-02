using System;
using System.IO;
using System.Text;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Reflection;
using System.Diagnostics;
using System.ComponentModel;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Xml;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Win32;

internal static class Program {
    internal static readonly string Root = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
    internal static string Bundle;
    internal static readonly string Profile = ChooseProfile();
    internal static readonly string Output = Path.Combine(Profile, "out");
    internal static string Python { get { return Path.Combine(Bundle, @"runtime\python\pythonw.exe"); } }
    internal static EventWaitHandle ShowRequest;
    internal static EventWaitHandle UpgradeExitRequest;
    const string UpgradeExitEvent = @"Local\HextechAssistantJD.UpgradeExit.v1";
    const string InstanceRegistryKey = @"Software\HextechAssistantJD";
    static string DefaultProfileDir() {
        return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), @"HextechAssistantJD\run");
    }
    static string ChooseProfile() {
        string requested = Environment.GetEnvironmentVariable("LOL_PROBE");
        string[] candidates = new string[] { requested,
            DefaultProfileDir(),
            Path.Combine(Path.GetTempPath(), "HextechAssistantJD"), Path.Combine(Root, "user-data") };
        foreach (string candidate in candidates) {
            if (String.IsNullOrWhiteSpace(candidate)) continue;
            try {
                string output = Path.Combine(candidate, "out"); Directory.CreateDirectory(output);
                string probe = Path.Combine(output, ".write-" + Guid.NewGuid().ToString("N"));
                using (var file = new FileStream(probe, FileMode.CreateNew, FileAccess.ReadWrite, FileShare.None, 1, FileOptions.DeleteOnClose)) file.WriteByte(1);
                return candidate;
            } catch (Exception) { }
        }
        return requested ?? Path.Combine(Root, "user-data");
    }

    [STAThread] static int Main(string[] args) {
        if (args.Length > 0 && args[0] == LeagueAutoStart.ClientArgument) {
            if (args.Length != 2) return 2;
            try {
                using (var client = LeagueAutoStart.OpenClient(args[1])) {
                    if (client == null || !LeagueAutoStart.LinkedTarget()) return 0;
                    return RunDesktop(client);
                }
            } catch (Exception error) { Log("league client launch: " + error.Message); return 2; }
        }
        if (args.Length > 0 && args[0] == LeagueAutoStart.SetupArgument) return 0;
        // Stale login entries must never turn into a desktop or a background worker.
        if (args.Length > 0 && (args[0] == LeagueAutoStart.WatchArgument || args[0] == LeagueAutoStart.StartArgument)) return 0;
        bool takeoverElevated = args.Length > 0 && args[0] == TakeoverElevatedArgument;
        if (args.Length==0) {
            try { if (LeagueAutoStart.OpenInstalled()) return 0; }
            catch (Exception error) { Log("league local copy: "+error.Message); }
        }
        return RunDesktop(null, takeoverElevated);
    }
    internal const string TakeoverElevatedArgument = "--takeover-elevated";
    internal static bool IsRunningAsAdministrator() {
        try {
            using (var identity = System.Security.Principal.WindowsIdentity.GetCurrent()) {
                return identity != null && new System.Security.Principal.WindowsPrincipal(identity)
                    .IsInRole(System.Security.Principal.WindowsBuiltInRole.Administrator);
            }
        } catch (Exception) { return false; }
    }
    static void TrySignalExistingWindow() {
        try { using (var request = EventWaitHandle.OpenExisting(@"Local\HextechAssistantJD.Show.v1")) request.Set(); }
        catch (WaitHandleCannotBeOpenedException) { }
        catch (UnauthorizedAccessException) {
            Log("desktop show signal denied (existing instance is likely elevated)");
        }
    }
    static int RunDesktop(LeagueAutoStart.ClientLifetime client, bool takeoverElevated = false) {
        bool automatic = client != null;
        ConfigureDpi();
        System.Windows.Media.RenderOptions.ProcessRenderMode = System.Windows.Interop.RenderMode.SoftwareOnly;
        Application.EnableVisualStyles(); Application.SetCompatibleTextRenderingDefault(false);
        bool first;
        Mutex mutex = null;
        try {
            mutex = new Mutex(true, @"Local\HextechAssistantJD.Desktop.v1", out first);
        } catch (UnauthorizedAccessException) {
            // An elevated administrator instance already holds Desktop.v1 with a stricter DACL.
            // Never exit silently on manual launch: show clear guidance so the user is not misled
            // into thinking the new version took over while the elevated old instance stays in tray.
            Log("desktop mutex access denied: an elevated instance is already running");
            if (!automatic) {
                string runningVer = DetectRunningDesktopVersion();
                string currentVer = CurrentAppVersion();
                string runningLabel = String.IsNullOrWhiteSpace(runningVer) ? "旧版" : ("v" + runningVer);
                string currentLabel = String.IsNullOrWhiteSpace(currentVer) ? "新版" : ("v" + currentVer);
                MessageBox.Show(
                    "检测到海克斯助手（" + runningLabel + "）正在以管理员权限在右下角托盘运行，当前标准权限启动的 " + currentLabel + " 无法直接接管。\r\n\r\n" +
                    "请先右键右下角托盘图标选择「退出」，再重新打开新版；\r\n" +
                    "或右键新版程序选择「以管理员身份运行」。",
                    "海克斯助手", MessageBoxButtons.OK, MessageBoxIcon.Information);
            }
            return 0;
        }
        using (mutex) {
            if (!first && automatic) {
                if (!LeagueAutoStart.TakeOverClosingDesktop(mutex, client)) return 0;
                first = true;
            }
            if (!first) {
                if (automatic) return 0;
                string currentVer = CurrentAppVersion();
                string runningVer = DetectRunningDesktopVersion();
                bool allowTakeover = takeoverElevated || IsNewerVersion(currentVer, runningVer);
                if (allowTakeover) {
                    TakeoverOutcome outcome = TryTakeOverOlderInstance(mutex, runningVer, currentVer, takeoverElevated);
                    if (outcome == TakeoverOutcome.Acquired) {
                        first = true;
                    } else if (outcome == TakeoverOutcome.BlockedInMatch) {
                        Log("desktop takeover deferred: existing instance is in active match");
                        MessageBox.Show(
                            "检测到当前正处于英雄联盟选人或对局中，为避免中断局内浮层，已暂缓接管。\r\n\r\n" +
                            "请在本局结束后重新打开新版程序。",
                            "海克斯助手", MessageBoxButtons.OK, MessageBoxIcon.Information);
                        return 0;
                    } else if (takeoverElevated) {
                        Log("desktop elevated takeover timed out");
                        return 0;
                    } else {
                        string oldLabel = String.IsNullOrWhiteSpace(runningVer) ? "旧版" : ("v" + runningVer);
                        string newLabel = String.IsNullOrWhiteSpace(currentVer) ? "新版" : ("v" + currentVer);
                        MessageBox.Show(
                            "检测到旧版海克斯助手（" + oldLabel + "）仍在后台托盘运行。\r\n\r\n" +
                            "请先右键右下角托盘图标选择「退出」，再重新打开新版（" + newLabel + "）。",
                            "海克斯助手", MessageBoxButtons.OK, MessageBoxIcon.Information);
                        return 0;
                    }
                }
                if (!first) {
                    try { LeagueAutoStart.SyncLink(null,LeagueAutoStart.ClientImage()); }
                    catch (Exception ex) { Log("league link update: "+ex.Message); }
                    TrySignalExistingWindow();
                    return 0;
                }
            }
            // Expose ownership before extracting the runtime. A second launch
            // during first-run extraction must be able to wait for this one.
            using (var managed = automatic ? new Mutex(false, LeagueAutoStart.ManagedInstanceMutex) : null)
            using (ShowRequest = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\HextechAssistantJD.Show.v1"))
            using (UpgradeExitRequest = new EventWaitHandle(false, EventResetMode.AutoReset, UpgradeExitEvent))
                {
                    RecordRunningInstance();
                    try {
                        if (String.IsNullOrWhiteSpace(Environment.GetEnvironmentVariable("LOL_PROBE"))) {
                            string defaultRunDir = DefaultProfileDir();
                            if (String.Equals(Path.GetFullPath(Profile).TrimEnd('\\', '/'), Path.GetFullPath(defaultRunDir).TrimEnd('\\', '/'), StringComparison.OrdinalIgnoreCase)) {
                                string legacyRunDir = Path.Combine(
                                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                    LegacyProfileMigration.LegacyRunRelativePath);
                                string migrationOutcome = LegacyProfileMigration.TryMigrateReadOnly(defaultRunDir, legacyRunDir);
                                Log("legacy migration: " + migrationOutcome);
                            }
                        }
                        Bundle = StandaloneBundle.Ensure();
                        CacheCleaner.RecordRuntimePairing(Root, CurrentAppVersion(), Bundle);
                        if (automatic && client.WaitOne(0)) return 0;
                        Log("desktop launch: " + (automatic ? "league-client pid=" + client.Pid : "manual") + " | " + Root);
                        using (var window = new AssistantWindow(false)) {
                            if (automatic) {
                                using (var context = new ApplicationContext()) {
                                    window.FormClosed += delegate { context.ExitThread(); };
                                    window.BeginBackgroundLaunch();
                                    using (client.WhenExited(window.OnClientExited)) Application.Run(context);
                                }
                            } else Application.Run(window);
                        }
                    } catch (Exception error) {
                        Log("startup: " + error);
                        string log = Path.Combine(Output, "desktop.log");
                        string details = File.Exists(log) ? "\r\n\r\n启动日志\r\n" + log : "";
                        if (!automatic)
                            MessageBox.Show(error.Message + details, "海克斯助手", MessageBoxButtons.OK, MessageBoxIcon.Error);
                        return 2;
                    } finally {
                        ClearRunningInstance();
                        try { mutex.ReleaseMutex(); } catch (ApplicationException) { }
                    }
                }
        }
        return 0;
    }
    internal static Version ParseAppVersion(string raw) {
        if (String.IsNullOrWhiteSpace(raw)) return null;
        string cleaned = raw.Trim();
        if (cleaned.StartsWith("v", StringComparison.OrdinalIgnoreCase)) cleaned = cleaned.Substring(1);
        int cut = cleaned.IndexOfAny(new char[] { '-', '+', ' ' });
        if (cut > 0) cleaned = cleaned.Substring(0, cut);
        Version parsed;
        return Version.TryParse(cleaned, out parsed) ? parsed : null;
    }
    internal static bool IsNewerVersion(string candidate, string running) {
        Version c = ParseAppVersion(candidate), r = ParseAppVersion(running);
        return c != null && r != null && c > r;
    }
    internal static string CurrentAppVersion() {
        var attr = (AssemblyInformationalVersionAttribute)Attribute.GetCustomAttribute(
            Assembly.GetExecutingAssembly(), typeof(AssemblyInformationalVersionAttribute));
        if (attr != null && !String.IsNullOrWhiteSpace(attr.InformationalVersion))
            return attr.InformationalVersion.Trim();
        try { return FileVersionInfo.GetVersionInfo(Assembly.GetExecutingAssembly().Location).ProductVersion; }
        catch (Exception) { return null; }
    }
    static void RecordRunningInstance() {
        try {
            string ver = CurrentAppVersion();
            int pid = Process.GetCurrentProcess().Id;
            using (RegistryKey key = Registry.CurrentUser.CreateSubKey(InstanceRegistryKey)) {
                if (!String.IsNullOrWhiteSpace(ver)) key.SetValue("RunningVersion", ver, RegistryValueKind.String);
                key.SetValue("RunningPid", pid, RegistryValueKind.DWord);
            }
        } catch (Exception) { }
    }
    static void ClearRunningInstance() {
        try {
            int pid = Process.GetCurrentProcess().Id;
            using (RegistryKey key = Registry.CurrentUser.OpenSubKey(InstanceRegistryKey, true)) {
                if (key == null) return;
                object stored = key.GetValue("RunningPid");
                if (stored is int && (int)stored == pid) {
                    key.DeleteValue("RunningPid", false);
                    key.DeleteValue("RunningVersion", false);
                }
            }
        } catch (Exception) { }
    }
    internal static bool IsAssistantExecutable(string file) {
        if (String.IsNullOrWhiteSpace(file)) return false;
        try {
            string name = Path.GetFileName(file);
            if (String.Equals(name, "海克斯助手.exe", StringComparison.OrdinalIgnoreCase))
                return true;
            var info = FileVersionInfo.GetVersionInfo(file);
            return String.Equals(info.ProductName, "海克斯助手", StringComparison.Ordinal);
        } catch (Exception) { return false; }
    }
    static string DetectRunningDesktopVersion() {
        int currentPid = Process.GetCurrentProcess().Id;
        int currentSession = Process.GetCurrentProcess().SessionId;
        try {
            using (RegistryKey key = Registry.CurrentUser.OpenSubKey(InstanceRegistryKey)) {
                if (key != null) {
                    object pidObj = key.GetValue("RunningPid");
                    string ver = key.GetValue("RunningVersion") as string;
                    if (pidObj is int && (int)pidObj != currentPid && Alive((int)pidObj) && !String.IsNullOrWhiteSpace(ver)) {
                        string img = LeagueAutoStart.ProcessImagePath((int)pidObj);
                        if (!String.IsNullOrEmpty(img) && IsAssistantExecutable(img)) return ver;
                    }
                }
            }
        } catch (Exception) { }
        try {
            foreach (Process proc in Process.GetProcesses()) {
                using (proc) {
                    try {
                        if (proc.Id == currentPid || proc.SessionId != currentSession) continue;
                        string file = LeagueAutoStart.ProcessImagePath(proc.Id);
                        if (String.IsNullOrEmpty(file)) {
                            file = proc.MainModule != null ? proc.MainModule.FileName : null;
                        }
                        if (String.IsNullOrEmpty(file) || !IsAssistantExecutable(file)) continue;
                        var info = FileVersionInfo.GetVersionInfo(file);
                        if (!String.IsNullOrWhiteSpace(info.ProductVersion)) return info.ProductVersion;
                    } catch (Exception) { }
                }
            }
        } catch (Exception) { }
        return null;
    }
    internal enum TakeoverOutcome {
        Acquired,
        BlockedInMatch,
        TimedOut,
        Unavailable
    }
    internal sealed class TakeoverHandshake {
        internal string RequestId;
        internal int RequesterPid;
        internal long ExpiresUtcTicks;
        internal string Reason;
    }
    internal static bool IsTakeoverRequestValid(TakeoverHandshake req, int currentPid, long nowUtcTicks, Func<int, bool> isAlive) {
        if (req == null || String.IsNullOrWhiteSpace(req.RequestId)) return false;
        if (req.RequesterPid <= 0 || req.RequesterPid == currentPid) return false;
        if (req.ExpiresUtcTicks <= nowUtcTicks) return false;
        return isAlive != null && isAlive(req.RequesterPid);
    }
    static void ClearTakeoverRequest(string expectedRequestId) {
        try {
            using (RegistryKey key = Registry.CurrentUser.OpenSubKey(InstanceRegistryKey, true)) {
                if (key == null) return;
                string stored = key.GetValue("TakeoverRequestId") as string;
                if (String.IsNullOrEmpty(expectedRequestId) || String.Equals(stored, expectedRequestId, StringComparison.Ordinal)) {
                    key.DeleteValue("TakeoverRequestId", false);
                    key.DeleteValue("TakeoverRequesterPid", false);
                    key.DeleteValue("TakeoverExpiresUtcTicks", false);
                    key.DeleteValue("TakeoverReason", false);
                }
            }
        } catch (Exception) { }
    }
    internal static TakeoverHandshake ReadTakeoverRequest() {
        try {
            using (RegistryKey key = Registry.CurrentUser.OpenSubKey(InstanceRegistryKey)) {
                if (key == null) return null;
                string reqId = key.GetValue("TakeoverRequestId") as string;
                object pidObj = key.GetValue("TakeoverRequesterPid");
                object expObj = key.GetValue("TakeoverExpiresUtcTicks");
                long expTicks = 0;
                if (expObj is long) expTicks = (long)expObj;
                else if (expObj is string) Int64.TryParse((string)expObj, out expTicks);
                if (String.IsNullOrWhiteSpace(reqId) || !(pidObj is int)) return null;
                return new TakeoverHandshake {
                    RequestId = reqId,
                    RequesterPid = (int)pidObj,
                    ExpiresUtcTicks = expTicks,
                    Reason = key.GetValue("TakeoverReason") as string
                };
            }
        } catch (Exception) { return null; }
    }
    internal static void WriteTakeoverReply(string requestId, string status) {
        if (String.IsNullOrWhiteSpace(requestId)) return;
        try {
            using (RegistryKey key = Registry.CurrentUser.CreateSubKey(InstanceRegistryKey)) {
                key.SetValue("TakeoverReplyId", requestId, RegistryValueKind.String);
                key.SetValue("TakeoverReplyStatus", status ?? "", RegistryValueKind.String);
            }
        } catch (Exception) { }
    }
    static string ReadTakeoverReply(string requestId) {
        if (String.IsNullOrWhiteSpace(requestId)) return null;
        try {
            using (RegistryKey key = Registry.CurrentUser.OpenSubKey(InstanceRegistryKey)) {
                if (key == null) return null;
                string replyId = key.GetValue("TakeoverReplyId") as string;
                if (!String.Equals(replyId, requestId, StringComparison.Ordinal)) return null;
                return key.GetValue("TakeoverReplyStatus") as string;
            }
        } catch (Exception) { return null; }
    }
    static TakeoverOutcome TryTakeOverOlderInstance(Mutex mutex, string runningVer, string currentVer, bool elevatedTakeover = false) {
        Log((elevatedTakeover ? "desktop elevated takeover: " : "desktop upgrade takeover: ")
            + "current=" + currentVer + " replacing running=" + (runningVer ?? "unknown"));
        string reqId = Guid.NewGuid().ToString("N");
        int currentPid = Process.GetCurrentProcess().Id;
        long expiresTicks = DateTime.UtcNow.AddSeconds(11).Ticks;
        try {
            using (RegistryKey key = Registry.CurrentUser.CreateSubKey(InstanceRegistryKey)) {
                key.SetValue("TakeoverRequestId", reqId, RegistryValueKind.String);
                key.SetValue("TakeoverRequesterPid", currentPid, RegistryValueKind.DWord);
                key.SetValue("TakeoverExpiresUtcTicks", expiresTicks.ToString(System.Globalization.CultureInfo.InvariantCulture), RegistryValueKind.String);
                key.SetValue("TakeoverReason", elevatedTakeover ? "elevated" : "upgrade", RegistryValueKind.String);
                key.DeleteValue("TakeoverReplyId", false);
                key.DeleteValue("TakeoverReplyStatus", false);
            }
        } catch (Exception ex) {
            Log("desktop takeover handshake write failed: " + ex.Message);
        }
        try {
            using (var exitEvent = EventWaitHandle.OpenExisting(UpgradeExitEvent)) exitEvent.Set();
        } catch (WaitHandleCannotBeOpenedException) {
            ClearTakeoverRequest(reqId);
            return TakeoverOutcome.Unavailable;
        } catch (UnauthorizedAccessException ex) {
            ClearTakeoverRequest(reqId);
            Log("desktop takeover signal denied: " + ex.Message);
            return TakeoverOutcome.Unavailable;
        } catch (Exception ex) {
            ClearTakeoverRequest(reqId);
            Log("desktop takeover signal failed: " + ex.Message);
            return TakeoverOutcome.Unavailable;
        }
        DateTime deadline = DateTime.UtcNow.AddSeconds(12);
        try {
            while (DateTime.UtcNow < deadline) {
                try {
                    if (mutex.WaitOne(150)) {
                        ClearTakeoverRequest(reqId);
                        return TakeoverOutcome.Acquired;
                    }
                } catch (AbandonedMutexException) {
                    ClearTakeoverRequest(reqId);
                    return TakeoverOutcome.Acquired;
                }
                string reply = ReadTakeoverReply(reqId);
                if (String.Equals(reply, "rejected_in_match", StringComparison.Ordinal)) {
                    ClearTakeoverRequest(reqId);
                    return TakeoverOutcome.BlockedInMatch;
                }
            }
        } finally {
            ClearTakeoverRequest(reqId);
        }
        return TakeoverOutcome.TimedOut;
    }
    internal static void ConfigureDpi() {
        // .NET Framework otherwise keeps legacy system-DPI behavior for
        // ElementHost, even when the EXE manifest already says PerMonitorV2.
        AppContext.SetSwitch("Switch.System.Windows.DoNotScaleForDpiChanges",false);
        AppContext.SetSwitch("Switch.System.Windows.DoNotUsePresentationDpiCapabilityTier2OrGreater",false);
        try { Native.SetProcessDpiAwarenessContext(new IntPtr(-4)); }
        catch(EntryPointNotFoundException) { Native.SetProcessDPIAware(); }
    }
    internal static string Quote(string value) { return "\"" + value.Replace("\"", "\\\"") + "\""; }
    internal static ProcessStartInfo PythonCommand(string script, string arguments) {
        var info = new ProcessStartInfo(Python, Quote(Path.Combine(Bundle, @"mvp\vision", script)) + " " + arguments);
        info.WorkingDirectory = Bundle; info.UseShellExecute = false; info.CreateNoWindow = true;
        info.EnvironmentVariables["LOL_PROBE"] = Profile;
        info.EnvironmentVariables["LOL_NODE"] = Path.Combine(Bundle, @"runtime\node\node.exe");
        info.EnvironmentVariables["PYTHONUTF8"] = "1";
        info.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";
        // These small image operations do not need a full BLAS thread pool.
        // Keep this local to our child processes; never change system settings.
        foreach (string key in new string[] { "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS" })
            info.EnvironmentVariables[key] = "1";
        return info;
    }
    internal static T ReadJson<T>(string path) {
        using (var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
            return (T)new DataContractJsonSerializer(typeof(T)).ReadObject(stream);
    }
    internal static bool Alive(int pid) {
        try { using (var process = Process.GetProcessById(pid)) return !process.HasExited; }
        catch (ArgumentException) { return false; }
    }
    internal static void Log(string message) {
        try { Directory.CreateDirectory(Output); File.AppendAllText(Path.Combine(Output, "desktop.log"), DateTime.Now.ToString("s") + " " + message + Environment.NewLine, Encoding.UTF8); }
        catch (Exception) { /* Diagnostic logging must never crash the app. */ }
    }
}
[DataContract] internal sealed class CheckResult {
    [DataMember] public string state;
    [DataMember] public bool ready;
    [DataMember] public string error;
}
[DataContract] internal sealed class Worker {
    [DataMember] public string name;
    [DataMember] public int pid;
    [DataMember] public bool alive;
}
[DataContract] internal sealed class Health {
    [DataMember] public int pid;
    [DataMember] public double wall;
    [DataMember] public string state;
    [DataMember] public Worker[] workers;
}
[DataContract] internal sealed class GameState {
    [DataMember] public string state;
    [DataMember] public double wall;
    [DataMember] public bool lobbyConfirmed;
    [DataMember] public string hero;
    [DataMember] public int? queueId;
    [DataMember] public string gameMode;
    [DataMember] public bool? isCustomGame;
    [DataMember] public int? mapId;
    [DataMember] public bool? isRankedTest;
    [DataMember] public string lcuPhase;
    [DataMember] public bool? draftAnonymous;
    [DataMember] public string lcuBlockedReason;
    [DataMember] public string source;
}
[DataContract] internal sealed class DataUpdateStatus {
    [DataMember] public string state;
    [DataMember] public string checkedAt;
    [DataMember] public string snapshotAt;
    [DataMember] public string error;
    [DataMember] public double nextCheck;
    [DataMember] public DataWindow window;
    [DataMember] public DataMeta installed;
    [DataMember] public int? sourceSeq;
    [DataMember] public HeadlinerReview headlinerRules;
    [DataMember] public StatisticsCoverage statisticsCoverage;
    [DataMember] public RegionalStatisticsWindow regionalWindow;
}
[DataContract] internal sealed class RegionalStatisticsWindow {
    [DataMember] public string title, start, endExclusive, sampleScope;
    [DataMember] public bool active, sampleGap;
}
[DataContract] internal sealed class StatisticsCoverage {
    [DataMember] public string gameBuild;
    [DataMember] public string status;
    [DataMember] public string[] sampleBuilds;
}
[DataContract] internal sealed class HeadlinerReview {
    [DataMember] public string gameBuild;
    [DataMember] public string status;
    [DataMember] public int headlinerCount;
}
[DataContract] internal sealed class DataMetaRoot {
    [DataMember] public DataMeta meta;
}
[DataContract] internal sealed class CardLayoutIndex {
    [DataMember] public string defaultId { get; set; }
    [DataMember] public CardLayoutOption[] layouts { get; set; }
}
[DataContract] internal sealed class CardLayoutOption {
    [DataMember] public string id { get; set; }
    [DataMember] public string name { get; set; }
}
[DataContract] internal sealed class DataMeta {
    [DataMember] public string patch;
    [DataMember] public int? sourceSeq;
    [DataMember] public string snapshotAt;
    [DataMember] public string balanceScope;
    [DataMember] public DataWindow window;
}
[DataContract] internal sealed class DataWindow {
    [DataMember] public string start;
    [DataMember] public string end_exclusive;
}
[DataContract] internal sealed class RankedCounterStatus {
    [DataMember] public bool exists;
    [DataMember] public string patch;
    [DataMember] public int champions;
    [DataMember] public int consensus;
}
[DataContract] internal sealed class RankedRunesStatus {
    [DataMember] public bool exists;
    [DataMember] public string patch;
    [DataMember] public int champions;
    [DataMember] public int pages;
    [DataMember] public int icons;
}
[DataContract] internal sealed class RankedInsightsStatus {
    [DataMember] public bool exists;
    [DataMember] public string patch;
    [DataMember] public int champions;
    [DataMember] public int soloKills;
    [DataMember] public int itemPrices;
}
[DataContract] internal sealed class RankedLedgerStatus {
    [DataMember] public bool exists;
    [DataMember] public int games;
    [DataMember] public string dbPath;
}
[DataContract] internal sealed class RankedSyncStatus {
    [DataMember] public string state;
    [DataMember] public string reason;
    [DataMember] public string patch;
    [DataMember] public string targetPatch;
    [DataMember] public string checkedAt;
    [DataMember] public string updatedAt;
    [DataMember] public string[] sources;
    [DataMember] public string degradedSource;
    [DataMember] public int completed;
    [DataMember] public int total;
    [DataMember] public string error;
    [DataMember] public string message;
}
[DataContract] internal sealed class RankedSyncCommand {
    [DataMember] public string action;
    [DataMember] public bool force;
    [DataMember] public double requestedAt;
}
[DataContract] internal sealed class RankedDataStatus {
    [DataMember] public bool ready;
    [DataMember] public string error;
    [DataMember] public RankedCounterStatus counter;
    [DataMember] public RankedRunesStatus runes;
    [DataMember] public RankedInsightsStatus insights;
    [DataMember] public RankedLedgerStatus ledger;
    [DataMember] public string installedPatch;
    [DataMember] public string snapshotPatch;
    [DataMember] public int? snapshotAgeDays;
    [DataMember] public bool stale;
    [DataMember] public string staleReason;
    [DataMember] public string staleMessage;
    [DataMember] public bool usingHotData;
    [DataMember] public RankedSyncStatus sync;
}
[DataContract] internal sealed class RankedClearLedgerResult {
    [DataMember] public bool ready;
    [DataMember] public bool existed;
    [DataMember] public int cleared;
    [DataMember] public int games;
    [DataMember] public string dbPath;
    [DataMember] public string error;
}
[DataContract] internal sealed class RankedLedgerOverview {
    [DataMember] public int totalGames;
    [DataMember] public int wins;
    [DataMember] public int losses;
    [DataMember] public double winRate;
    [DataMember] public int avgGoldDiff14;
    [DataMember] public double avgCsDiff14;
    [DataMember] public double avgKills14;
    [DataMember] public double avgDeaths14;
    [DataMember] public double avgEnemyDeaths14;
    [DataMember] public int totalKills14;
    [DataMember] public int totalDeaths14;
    [DataMember] public int timelineGames;
    [DataMember] public bool hasTimelineKd;
}
[DataContract] internal sealed class RankedLedgerRecentMatch {
    [DataMember] public long gameId;
    [DataMember] public bool win;
    [DataMember] public int myChampionId;
    [DataMember] public string myChampionName;
    [DataMember] public int enemyChampionId;
    [DataMember] public string enemyChampionName;
    [DataMember] public string lane;
    [DataMember] public string laneLabel;
    [DataMember] public int goldDiff14;
    [DataMember] public double csDiff14;
    [DataMember] public int kills14;
    [DataMember] public int deaths14;
    [DataMember] public int enemyDeaths14;
    [DataMember] public double laneScore14;
    [DataMember] public long gameCreation;
}
[DataContract] internal sealed class RankedLedgerEnemyRank {
    [DataMember] public int championId;
    [DataMember] public string championName;
    [DataMember] public string lane;
    [DataMember] public string laneLabel;
    [DataMember] public int games;
    [DataMember] public int wins;
    [DataMember] public int losses;
    [DataMember] public double winRate;
    [DataMember] public int avgGoldDiff14;
    [DataMember] public double avgCsDiff14;
    [DataMember] public double laneScore14;
}
[DataContract] internal sealed class RankedLedgerLaneStat {
    [DataMember] public string lane;
    [DataMember] public string laneLabel;
    [DataMember] public string shortLabel;
    [DataMember] public int games;
    [DataMember] public int wins;
    [DataMember] public int losses;
    [DataMember] public double winRate;
    [DataMember] public int avgGoldDiff14;
    [DataMember] public double avgCsDiff14;
    [DataMember] public double laneScore14;
}
[DataContract] internal sealed class RankedLedgerSyncResult {
    [DataMember] public bool synced;
    [DataMember] public string reason;
    [DataMember] public string errorCode;
    [DataMember] public int updated;
    [DataMember] public int deleted;
}
[DataContract] internal sealed class RankedLedgerDashboard {
    [DataMember] public bool ready;
    [DataMember] public bool empty;
    [DataMember] public string error;
    [DataMember] public RankedLedgerOverview overview;
    [DataMember] public RankedLedgerRecentMatch[] recentMatches;
    [DataMember] public RankedLedgerEnemyRank[] nemesisTop5;
    [DataMember] public RankedLedgerEnemyRank[] preyTop5;
    [DataMember] public RankedLedgerLaneStat[] laneBreakdown;
    [DataMember] public RankedLedgerSyncResult syncResult;
}
internal static class LegacyProfileMigration {
    internal const string SentinelFileName = ".migrated_from_legacy";
    internal const string LegacyRunRelativePath = @"LOLHextechAssistant\run"; // LEGACY_READONLY_MIGRATION_ONLY
    const string LegacyPrivateRepoMarker = "hextech-assistant-releases"; // LEGACY_READONLY_MIGRATION_ONLY

    static bool IsSafeRegularFile(string path, long maxBytes = long.MaxValue) {
        try {
            if (!File.Exists(path)) return false;
            if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0) return false;
            long len = new FileInfo(path).Length;
            return len > 0 && len <= maxBytes;
        } catch (Exception) { return false; }
    }

    static bool CopyFileReadOnlyAtomic(string sourcePath, string targetPath) {
        string temp = targetPath + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try {
            using (var input = new FileStream(sourcePath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
            using (var output = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None)) {
                input.CopyTo(output);
                output.Flush(true);
            }
            File.Move(temp, targetPath);
            return true;
        } catch (Exception ex) {
            Program.Log("legacy migration file copy skipped (" + Path.GetFileName(sourcePath) + "): " + ex.Message);
            return false;
        } finally {
            try { if (File.Exists(temp)) File.Delete(temp); } catch (Exception) { }
        }
    }

    static bool ShouldSkipSettingKey(string keyName) {
        if (String.IsNullOrWhiteSpace(keyName)) return true;
        string low = keyName.ToLowerInvariant();
        if (low == "tokenprotected" || low == "autocheckonstartup") return true;
        return low.Contains("updater")
            || low.Contains("token")
            || low.Contains("secret")
            || low.Contains("credential")
            || low.Contains("password")
            || low.Contains("repo");
    }

    static bool ContainsLegacyRepoMarker(XmlNode node) {
        if (node == null) return false;
        if (node.InnerText != null && node.InnerText.IndexOf(LegacyPrivateRepoMarker, StringComparison.OrdinalIgnoreCase) >= 0)
            return true;
        return false;
    }

    internal static string TryMigrateReadOnly(string targetRunDir, string legacyRunDir) {
        try {
            if (String.IsNullOrWhiteSpace(targetRunDir)) return "skipped_invalid";
            string sentinel = Path.Combine(targetRunDir, SentinelFileName);
            string targetLedger = Path.Combine(targetRunDir, "ranked_ledger.db");
            string targetSettings = Path.Combine(targetRunDir, "settings.json");
            if (File.Exists(sentinel) || File.Exists(targetLedger) || File.Exists(targetSettings))
                return "skipped_initialized";
            if (String.IsNullOrWhiteSpace(legacyRunDir) || !Directory.Exists(legacyRunDir))
                return "skipped_no_legacy";
            if ((File.GetAttributes(legacyRunDir) & FileAttributes.ReparsePoint) != 0)
                return "skipped_no_legacy";

            string legacyLedger = Path.Combine(legacyRunDir, "ranked_ledger.db");
            string legacyLedgerWal = Path.Combine(legacyRunDir, "ranked_ledger.db-wal");
            string legacySettings = Path.Combine(legacyRunDir, "settings.json");
            bool hasLegacyLedger = IsSafeRegularFile(legacyLedger);
            XmlDocument legacyDoc = null;
            bool hasRankedSettings = false;

            if (IsSafeRegularFile(legacySettings, 1048576)) {
                try {
                    string rawSettings;
                    using (var fs = new FileStream(legacySettings, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                    using (var sr = new StreamReader(fs, Encoding.UTF8, true)) {
                        rawSettings = sr.ReadToEnd();
                    }
                    byte[] jsonBytes = Encoding.UTF8.GetBytes(rawSettings.TrimStart('\uFEFF'));
                    using (var reader = JsonReaderWriterFactory.CreateJsonReader(jsonBytes, XmlDictionaryReaderQuotas.Max)) {
                        var doc = new XmlDocument();
                        doc.Load(reader);
                        if (doc.DocumentElement != null && doc.DocumentElement.GetAttribute("type") == "object") {
                            legacyDoc = doc;
                            foreach (XmlNode child in doc.DocumentElement.ChildNodes) {
                                var el = child as XmlElement;
                                if (el != null && el.LocalName.StartsWith("ranked_", StringComparison.Ordinal)) {
                                    hasRankedSettings = true;
                                    break;
                                }
                            }
                        }
                    }
                } catch (Exception ex) {
                    Program.Log("legacy migration settings inspect failed: " + ex.Message);
                }
            }

            if (!hasLegacyLedger && !hasRankedSettings)
                return "skipped_no_mod_evidence";

            Directory.CreateDirectory(targetRunDir);
            bool copiedLedger = false;
            if (hasLegacyLedger) {
                copiedLedger = CopyFileReadOnlyAtomic(legacyLedger, targetLedger);
                if (copiedLedger && IsSafeRegularFile(legacyLedgerWal)) {
                    CopyFileReadOnlyAtomic(legacyLedgerWal, targetLedger + "-wal");
                }
            }

            bool copiedSettings = false;
            if (legacyDoc != null && legacyDoc.DocumentElement != null) {
                var outDoc = new XmlDocument();
                XmlElement outRoot = outDoc.CreateElement("root");
                outRoot.SetAttribute("type", "object");
                outDoc.AppendChild(outRoot);
                int keptCount = 0;
                foreach (XmlNode child in legacyDoc.DocumentElement.ChildNodes) {
                    var el = child as XmlElement;
                    if (el == null) continue;
                    if (ShouldSkipSettingKey(el.LocalName)) continue;
                    if (ContainsLegacyRepoMarker(el)) continue;
                    outRoot.AppendChild(outDoc.ImportNode(el, true));
                    keptCount++;
                }
                if (keptCount > 0) {
                    string temp = targetSettings + "." + Guid.NewGuid().ToString("N") + ".tmp";
                    try {
                        using (var output = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                        using (var writer = JsonReaderWriterFactory.CreateJsonWriter(output, Encoding.UTF8, true, true, "  ")) {
                            outDoc.WriteTo(writer);
                            writer.Flush();
                            output.Flush(true);
                        }
                        File.Move(temp, targetSettings);
                        copiedSettings = true;
                    } catch (Exception ex) {
                        Program.Log("legacy migration settings write skipped: " + ex.Message);
                    } finally {
                        try { if (File.Exists(temp)) File.Delete(temp); } catch (Exception) { }
                    }
                }
            }

            string markerTemp = sentinel + "." + Guid.NewGuid().ToString("N") + ".tmp";
            try {
                string body = DateTime.UtcNow.ToString("o", System.Globalization.CultureInfo.InvariantCulture)
                    + ";ledger=" + (copiedLedger ? "true" : "false")
                    + ";settings=" + (copiedSettings ? "true" : "false") + "\n";
                File.WriteAllText(markerTemp, body, new UTF8Encoding(false));
                if (!File.Exists(sentinel)) File.Move(markerTemp, sentinel);
            } finally {
                try { if (File.Exists(markerTemp)) File.Delete(markerTemp); } catch (Exception) { }
            }
            return "migrated";
        } catch (Exception ex) {
            Program.Log("legacy migration error: " + ex.Message);
            return "error";
        }
    }
}

internal sealed class CacheCleanSummary {
    public int CandidateDirs;
    public int RemovedDirs;
    public int SkippedDirs;
    public long ReclaimableBytes;
    public long FreedBytes;
    public string[] CandidatePaths = new string[0];
    public string[] RemovedPaths = new string[0];
    public string[] SkippedPaths = new string[0];
}
internal static class CacheCleaner {
    static readonly System.Text.RegularExpressions.Regex AppVersionPattern =
        new System.Text.RegularExpressions.Regex(@"^[0-9]+(\.[0-9]+){1,3}$", System.Text.RegularExpressions.RegexOptions.CultureInvariant);
    static readonly System.Text.RegularExpressions.Regex BundleDirPattern =
        new System.Text.RegularExpressions.Regex(@"^r6-[0-9a-fA-F]{8,64}$", System.Text.RegularExpressions.RegexOptions.CultureInvariant);
    static readonly System.Text.RegularExpressions.Regex ReleaseInstallerNamePattern =
        new System.Text.RegularExpressions.Regex(@"^HextechAssistant-[0-9]+(\.[0-9]+){1,3}\.exe$", System.Text.RegularExpressions.RegexOptions.CultureInvariant | System.Text.RegularExpressions.RegexOptions.IgnoreCase);
    static readonly System.Text.RegularExpressions.Regex InstallerTempPattern =
        new System.Text.RegularExpressions.Regex(@"^(海克斯助手\.exe|海克斯助手联动\.exe)\.[0-9a-fA-F]{32}\.tmp$", System.Text.RegularExpressions.RegexOptions.CultureInvariant | System.Text.RegularExpressions.RegexOptions.IgnoreCase);
    const string RuntimePairingRegistryKey = @"Software\HextechAssistantJD\BundlePairing";

    internal static void RecordRuntimePairing(string appDir, string appVersion, string bundleDir) {
        try {
            string normApp = NormalizeDir(appDir);
            string normBundle = NormalizeDir(bundleDir);
            if (String.IsNullOrEmpty(normApp) || String.IsNullOrEmpty(normBundle)) return;
            using (RegistryKey key = Registry.CurrentUser.CreateSubKey(RuntimePairingRegistryKey)) {
                key.SetValue(normApp, normBundle, RegistryValueKind.String);
                if (!String.IsNullOrWhiteSpace(appVersion))
                    key.SetValue("ver:" + appVersion.Trim(), normBundle, RegistryValueKind.String);
            }
        } catch (Exception) { }
    }

    static Dictionary<string, string> ReadRuntimePairings() {
        var map = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        try {
            using (RegistryKey key = Registry.CurrentUser.OpenSubKey(RuntimePairingRegistryKey)) {
                if (key == null) return map;
                foreach (string name in key.GetValueNames()) {
                    string val = key.GetValue(name) as string;
                    if (!String.IsNullOrWhiteSpace(name) && !String.IsNullOrWhiteSpace(val)) {
                        string normVal = NormalizeDir(val);
                        if (!String.IsNullOrEmpty(normVal)) map[name] = normVal;
                    }
                }
            }
        } catch (Exception) { }
        return map;
    }

    static string NormalizeDir(string path) {
        if (String.IsNullOrWhiteSpace(path)) return null;
        try { return Path.GetFullPath(path).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar); }
        catch (Exception) { return null; }
    }
    static bool SameDir(string a, string b) {
        return !String.IsNullOrEmpty(a) && !String.IsNullOrEmpty(b) && String.Equals(a, b, StringComparison.OrdinalIgnoreCase);
    }
    static bool PathsOverlap(string dirA, string dirB) {
        string a = NormalizeDir(dirA), b = NormalizeDir(dirB);
        if (String.IsNullOrEmpty(a) || String.IsNullOrEmpty(b)) return false;
        if (SameDir(a, b)) return true;
        string aPrefix = a + Path.DirectorySeparatorChar;
        string bPrefix = b + Path.DirectorySeparatorChar;
        return b.StartsWith(aPrefix, StringComparison.OrdinalIgnoreCase)
            || a.StartsWith(bPrefix, StringComparison.OrdinalIgnoreCase);
    }
    static bool IsDirectSafeChild(string parentFull, DirectoryInfo child) {
        if (String.IsNullOrEmpty(parentFull) || child == null) return false;
        try {
            if ((child.Attributes & FileAttributes.ReparsePoint) != 0) return false;
            string childFull = NormalizeDir(child.FullName);
            if (String.IsNullOrEmpty(childFull)) return false;
            string expectedPrefix = parentFull + Path.DirectorySeparatorChar;
            if (!childFull.StartsWith(expectedPrefix, StringComparison.OrdinalIgnoreCase)) return false;
            if (String.Equals(child.Name, "run", StringComparison.OrdinalIgnoreCase)
                || String.Equals(child.Name, "user-data", StringComparison.OrdinalIgnoreCase)) return false;
            return true;
        } catch (Exception) { return false; }
    }
    static bool IsProtectedUserDirName(string name) {
        if (String.IsNullOrWhiteSpace(name)) return true;
        return String.Equals(name, "user-data", StringComparison.OrdinalIgnoreCase)
            || String.Equals(name, "run", StringComparison.OrdinalIgnoreCase)
            || String.Equals(name, "profile", StringComparison.OrdinalIgnoreCase);
    }
    static bool IsProtectedUserFileName(string fileName) {
        if (String.IsNullOrWhiteSpace(fileName)) return true;
        string lower = fileName.ToLowerInvariant();
        if (lower.EndsWith(".db", StringComparison.Ordinal)
            || lower.EndsWith(".db-wal", StringComparison.Ordinal)
            || lower.EndsWith(".db-shm", StringComparison.Ordinal)
            || lower.EndsWith(".db-journal", StringComparison.Ordinal)
            || lower.EndsWith(".sqlite", StringComparison.Ordinal)
            || lower.EndsWith(".sqlite3", StringComparison.Ordinal))
            return true;
        if (lower == "settings.json"
            || lower == "updater-config.json"
            || lower == "card-layouts.json"
            || lower == "ranked_preview.json"
            || lower == "states.jsonl"
            || lower == "desktop.log"
            || lower.Contains("ledger")
            || lower.Contains("token")
            || lower.Contains("secret")
            || lower.Contains("credential"))
            return true;
        return false;
    }
    static bool IsWhitelistedAppFile(string fileName) {
        if (String.IsNullOrWhiteSpace(fileName)) return false;
        return String.Equals(fileName, "海克斯助手.exe", StringComparison.OrdinalIgnoreCase)
            || String.Equals(fileName, "海克斯助手联动.exe", StringComparison.OrdinalIgnoreCase)
            || ReleaseInstallerNamePattern.IsMatch(fileName)
            || InstallerTempPattern.IsMatch(fileName);
    }
    static bool HasAnyProtectedUserContentRecursive(string dirPath, ICollection<string> protectedRoots) {
        string normDir = NormalizeDir(dirPath);
        if (String.IsNullOrEmpty(normDir)) return true;
        if (protectedRoots != null) {
            foreach (string root in protectedRoots) {
                if (PathsOverlap(normDir, root)) return true;
            }
        }
        var stack = new Stack<string>();
        stack.Push(normDir);
        try {
            while (stack.Count > 0) {
                string current = stack.Pop();
                if ((File.GetAttributes(current) & FileAttributes.ReparsePoint) != 0) return true;
                if (protectedRoots != null) {
                    foreach (string root in protectedRoots) {
                        if (PathsOverlap(current, root)) return true;
                    }
                }
                foreach (string file in Directory.GetFiles(current)) {
                    if ((File.GetAttributes(file) & FileAttributes.ReparsePoint) != 0) return true;
                    if (IsProtectedUserFileName(Path.GetFileName(file))) return true;
                }
                foreach (string sub in Directory.GetDirectories(current)) {
                    if ((File.GetAttributes(sub) & FileAttributes.ReparsePoint) != 0) return true;
                    if (IsProtectedUserDirName(Path.GetFileName(sub))) return true;
                    stack.Push(sub);
                }
            }
            return false;
        } catch (Exception) {
            // Fail closed on any scan/permission/IO error: never delete when safety cannot be proven.
            return true;
        }
    }
    static bool IsSafeWhitelistedAppDir(string dirPath, ICollection<string> protectedRoots, out List<string> whitelistedFiles) {
        whitelistedFiles = new List<string>();
        if (HasAnyProtectedUserContentRecursive(dirPath, protectedRoots)) return false;
        try {
            // Release app/<ver> directories only hold known release executables.
            // Any subdirectory (such as user-data or custom folders) or unknown file aborts deletion.
            if (Directory.GetDirectories(dirPath).Length > 0) return false;
            foreach (string file in Directory.GetFiles(dirPath)) {
                if ((File.GetAttributes(file) & FileAttributes.ReparsePoint) != 0) return false;
                string name = Path.GetFileName(file);
                if (!IsWhitelistedAppFile(name)) return false;
                whitelistedFiles.Add(file);
            }
            return true;
        } catch (Exception) {
            whitelistedFiles.Clear();
            return false;
        }
    }
    [DataContract] sealed class BundleManifestEntry {
        [DataMember(Name = "path")] public string path;
    }
    [DataContract] sealed class BundleManifestDoc {
        [DataMember(Name = "files")] public BundleManifestEntry[] files;
    }
    static HashSet<string> TryReadBundleManifestAllowed(string bundleDir) {
        string manifestPath = Path.Combine(bundleDir, "manifest.json");
        if (!File.Exists(manifestPath)) return null;
        try {
            using (var stream = new FileStream(manifestPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete)) {
                var doc = (BundleManifestDoc)new DataContractJsonSerializer(typeof(BundleManifestDoc)).ReadObject(stream);
                if (doc == null || doc.files == null) return new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                var allowed = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { "manifest.json", ".complete" };
                foreach (var entry in doc.files) {
                    if (entry != null && !String.IsNullOrWhiteSpace(entry.path)) {
                        allowed.Add(entry.path.Replace('/', Path.DirectorySeparatorChar).TrimStart(Path.DirectorySeparatorChar));
                    }
                }
                return allowed;
            }
        } catch (Exception) {
            return new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        }
    }
    static bool IsSafeBundleDir(string dirPath, ICollection<string> protectedRoots) {
        if (HasAnyProtectedUserContentRecursive(dirPath, protectedRoots)) return false;
        try {
            string normRoot = NormalizeDir(dirPath);
            if (String.IsNullOrEmpty(normRoot)) return false;
            HashSet<string> manifestAllowed = TryReadBundleManifestAllowed(normRoot);
            if (manifestAllowed != null) {
                if (manifestAllowed.Count == 0) return false;
                var stack = new Stack<string>();
                stack.Push(normRoot);
                while (stack.Count > 0) {
                    string current = stack.Pop();
                    foreach (string file in Directory.GetFiles(current)) {
                        string rel = file.Substring(normRoot.Length).TrimStart(Path.DirectorySeparatorChar);
                        if (manifestAllowed.Contains(rel)) continue;
                        string fileName = Path.GetFileName(file);
                        string parentName = Path.GetFileName(Path.GetDirectoryName(file));
                        if (String.Equals(parentName, "__pycache__", StringComparison.OrdinalIgnoreCase)
                            && fileName.EndsWith(".pyc", StringComparison.OrdinalIgnoreCase)) continue;
                        return false;
                    }
                    foreach (string sub in Directory.GetDirectories(current)) {
                        if ((File.GetAttributes(sub) & FileAttributes.ReparsePoint) != 0) return false;
                        stack.Push(sub);
                    }
                }
            }
            return true;
        } catch (Exception) {
            return false;
        }
    }
    static HashSet<string> CollectActiveProcessDirs() {
        var dirs = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        try {
            int mySession = Process.GetCurrentProcess().SessionId;
            foreach (Process proc in Process.GetProcesses()) {
                using (proc) {
                    try {
                        if (proc.SessionId != mySession) continue;
                        string img = LeagueAutoStart.ProcessImagePath(proc.Id);
                        if (String.IsNullOrEmpty(img)) continue;
                        string parent = NormalizeDir(Path.GetDirectoryName(img));
                        if (!String.IsNullOrEmpty(parent)) dirs.Add(parent);
                    } catch (Exception) { }
                }
            }
        } catch (Exception) { }
        return dirs;
    }
    static long MeasureDirectoryBytes(string dirPath) {
        long total = 0;
        var stack = new Stack<string>();
        stack.Push(dirPath);
        while (stack.Count > 0) {
            string current = stack.Pop();
            try {
                foreach (string file in Directory.GetFiles(current)) {
                    try { total += new FileInfo(file).Length; }
                    catch (IOException) { }
                    catch (UnauthorizedAccessException) { }
                }
                foreach (string sub in Directory.GetDirectories(current)) {
                    try {
                        if ((File.GetAttributes(sub) & FileAttributes.ReparsePoint) == 0) stack.Push(sub);
                    } catch (IOException) { }
                      catch (UnauthorizedAccessException) { }
                }
            } catch (IOException) { }
              catch (UnauthorizedAccessException) { }
        }
        return total;
    }
    static bool DeleteDirectoryNonRecursiveSafe(string dirPath, bool appWhitelistOnly, ICollection<string> protectedRoots) {
        if (appWhitelistOnly) {
            List<string> files;
            if (!IsSafeWhitelistedAppDir(dirPath, protectedRoots, out files)) return false;
            foreach (string file in files) {
                File.Delete(file);
            }
            if (Directory.GetFiles(dirPath).Length == 0 && Directory.GetDirectories(dirPath).Length == 0) {
                Directory.Delete(dirPath, false);
                return true;
            }
            return false;
        }
        if (!IsSafeBundleDir(dirPath, protectedRoots)) return false;
        // Bottom-up non-recursive delete after full safety verification.
        var dirs = new List<string>();
        var stack = new Stack<string>();
        stack.Push(dirPath);
        while (stack.Count > 0) {
            string cur = stack.Pop();
            if ((File.GetAttributes(cur) & FileAttributes.ReparsePoint) != 0) return false;
            dirs.Add(cur);
            foreach (string sub in Directory.GetDirectories(cur)) {
                if ((File.GetAttributes(sub) & FileAttributes.ReparsePoint) != 0) return false;
                stack.Push(sub);
            }
        }
        for (int i = dirs.Count - 1; i >= 0; i--) {
            foreach (string file in Directory.GetFiles(dirs[i])) {
                File.Delete(file);
            }
            Directory.Delete(dirs[i], false);
        }
        return true;
    }
    static List<string> SelectRemovableAppDirs(
        string appRoot, string currentAppDir, string currentAppVersion,
        ICollection<string> protectedRoots, ICollection<string> protectedAppDirs,
        out List<string> keptAppDirs, out List<string> keptAppVersions) {
        var removable = new List<string>();
        keptAppDirs = new List<string>();
        keptAppVersions = new List<string>();
        string rootFull = NormalizeDir(appRoot);
        if (String.IsNullOrEmpty(rootFull) || !Directory.Exists(rootFull)) return removable;
        string curDirFull = NormalizeDir(currentAppDir);
        Version curVer = Program.ParseAppVersion(currentAppVersion);
        if (!String.IsNullOrEmpty(curDirFull)) keptAppDirs.Add(curDirFull);
        if (!String.IsNullOrWhiteSpace(currentAppVersion)) keptAppVersions.Add(currentAppVersion.Trim());

        var lowerVersions = new List<Tuple<Version, DateTime, string>>();
        try {
            foreach (var dir in new DirectoryInfo(rootFull).GetDirectories()) {
                if (!IsDirectSafeChild(rootFull, dir)) continue;
                if (!AppVersionPattern.IsMatch(dir.Name)) continue;
                Version parsed;
                if (!Version.TryParse(dir.Name, out parsed)) continue;
                string full = NormalizeDir(dir.FullName);
                bool isCurrent = SameDir(full, curDirFull) || (curVer != null && parsed == curVer);
                bool isLinkedOrActive = false;
                if (protectedAppDirs != null) {
                    foreach (string pDir in protectedAppDirs) {
                        if (PathsOverlap(full, pDir)) { isLinkedOrActive = true; break; }
                    }
                }
                if (isCurrent || isLinkedOrActive) {
                    keptAppDirs.Add(full);
                    keptAppVersions.Add(dir.Name);
                    continue;
                }
                // Never delete a version newer than the currently running rollback instance.
                if (curVer != null && parsed > curVer) {
                    keptAppDirs.Add(full);
                    keptAppVersions.Add(dir.Name);
                    continue;
                }
                List<string> unused;
                if (!IsSafeWhitelistedAppDir(full, protectedRoots, out unused)) {
                    keptAppDirs.Add(full);
                    keptAppVersions.Add(dir.Name);
                    continue;
                }
                lowerVersions.Add(Tuple.Create(parsed, dir.LastWriteTimeUtc, full));
            }
        } catch (IOException) { }
          catch (UnauthorizedAccessException) { }

        lowerVersions.Sort(delegate(Tuple<Version, DateTime, string> a, Tuple<Version, DateTime, string> b) {
            int cmp = b.Item1.CompareTo(a.Item1);
            if (cmp != 0) return cmp;
            cmp = b.Item2.CompareTo(a.Item2);
            return cmp != 0 ? cmp : StringComparer.OrdinalIgnoreCase.Compare(b.Item3, a.Item3);
        });
        // Protect the most recent LOWER rollback version; only older safe versions are candidates.
        if (lowerVersions.Count > 0) {
            keptAppDirs.Add(lowerVersions[0].Item3);
            keptAppVersions.Add(Path.GetFileName(lowerVersions[0].Item3));
        }
        for (int i = 1; i < lowerVersions.Count; i++) removable.Add(lowerVersions[i].Item3);
        return removable;
    }
    static List<string> SelectRemovableBundleDirs(
        string bundlesRoot, string currentBundleDir,
        ICollection<string> protectedRoots, ICollection<string> protectedBundles) {
        var removable = new List<string>();
        string rootFull = NormalizeDir(bundlesRoot);
        if (String.IsNullOrEmpty(rootFull) || !Directory.Exists(rootFull)) return removable;
        string curDirFull = NormalizeDir(currentBundleDir);

        var others = new List<Tuple<DateTime, string>>();
        try {
            foreach (var dir in new DirectoryInfo(rootFull).GetDirectories()) {
                if (!IsDirectSafeChild(rootFull, dir)) continue;
                if (!BundleDirPattern.IsMatch(dir.Name)) continue;
                string full = NormalizeDir(dir.FullName);
                if (SameDir(full, curDirFull)) continue;
                bool isPairedProtected = false;
                if (protectedBundles != null) {
                    foreach (string pb in protectedBundles) {
                        if (SameDir(full, pb)) { isPairedProtected = true; break; }
                    }
                }
                if (isPairedProtected) continue;
                if (!IsSafeBundleDir(full, protectedRoots)) continue;
                others.Add(Tuple.Create(dir.LastWriteTimeUtc, full));
            }
        } catch (IOException) { }
          catch (UnauthorizedAccessException) { }

        others.Sort(delegate(Tuple<DateTime, string> a, Tuple<DateTime, string> b) {
            int cmp = b.Item1.CompareTo(a.Item1);
            return cmp != 0 ? cmp : StringComparer.OrdinalIgnoreCase.Compare(b.Item2, a.Item2);
        });
        // Keep current bundle + paired bundles of kept versions + at least 1 recent fallback bundle.
        int keepFallback = (protectedBundles != null && protectedBundles.Count > 0) ? 0 : 1;
        for (int i = keepFallback; i < others.Count; i++) removable.Add(others[i].Item2);
        return removable;
    }
    static void BuildProtectionSets(
        string[] extraProtectedRoots, string[] extraProtectedAppDirs, string[] extraProtectedBundles,
        Dictionary<string, string> pairings, List<string> keptAppDirs, List<string> keptAppVersions,
        out HashSet<string> protectedRoots, out HashSet<string> protectedAppDirs, out HashSet<string> protectedBundles) {
        protectedRoots = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        protectedAppDirs = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        protectedBundles = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        if (extraProtectedRoots != null) {
            foreach (string r in extraProtectedRoots) {
                string n = NormalizeDir(r);
                if (!String.IsNullOrEmpty(n)) protectedRoots.Add(n);
            }
        }
        if (extraProtectedAppDirs != null) {
            foreach (string d in extraProtectedAppDirs) {
                string n = NormalizeDir(d);
                if (!String.IsNullOrEmpty(n)) protectedAppDirs.Add(n);
            }
        }
        if (extraProtectedBundles != null) {
            foreach (string b in extraProtectedBundles) {
                string n = NormalizeDir(b);
                if (!String.IsNullOrEmpty(n)) protectedBundles.Add(n);
            }
        }
        if (pairings != null) {
            if (keptAppDirs != null) {
                foreach (string d in keptAppDirs) {
                    string paired;
                    if (!String.IsNullOrEmpty(d) && pairings.TryGetValue(d, out paired)) protectedBundles.Add(paired);
                }
            }
            if (keptAppVersions != null) {
                foreach (string v in keptAppVersions) {
                    string paired;
                    if (!String.IsNullOrWhiteSpace(v) && pairings.TryGetValue("ver:" + v.Trim(), out paired)) protectedBundles.Add(paired);
                }
            }
        }
    }
    internal static CacheCleanSummary InspectWithContext(
        string appRoot, string bundlesRoot, string currentAppDir, string currentAppVersion, string currentBundleDir,
        string[] protectedRootsArg, string[] protectedAppDirsArg, string[] protectedBundlesArg,
        Dictionary<string, string> pairings = null) {
        var baseRoots = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        if (protectedRootsArg != null) {
            foreach (string r in protectedRootsArg) { string n = NormalizeDir(r); if (!String.IsNullOrEmpty(n)) baseRoots.Add(n); }
        }
        var baseAppDirs = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        if (protectedAppDirsArg != null) {
            foreach (string d in protectedAppDirsArg) { string n = NormalizeDir(d); if (!String.IsNullOrEmpty(n)) baseAppDirs.Add(n); }
        }
        List<string> keptAppDirs, keptAppVersions;
        var appCandidates = SelectRemovableAppDirs(appRoot, currentAppDir, currentAppVersion, baseRoots, baseAppDirs, out keptAppDirs, out keptAppVersions);
        HashSet<string> allRoots, allApps, allBundles;
        BuildProtectionSets(protectedRootsArg, protectedAppDirsArg, protectedBundlesArg, pairings, keptAppDirs, keptAppVersions,
            out allRoots, out allApps, out allBundles);
        var bundleCandidates = SelectRemovableBundleDirs(bundlesRoot, currentBundleDir, allRoots, allBundles);

        var candidates = new List<string>();
        candidates.AddRange(appCandidates);
        candidates.AddRange(bundleCandidates);
        long totalBytes = 0;
        foreach (string path in candidates) totalBytes += MeasureDirectoryBytes(path);
        return new CacheCleanSummary {
            CandidateDirs = candidates.Count,
            ReclaimableBytes = totalBytes,
            CandidatePaths = candidates.ToArray()
        };
    }
    internal static CacheCleanSummary CleanWithContext(
        string appRoot, string bundlesRoot, string currentAppDir, string currentAppVersion, string currentBundleDir,
        string[] protectedRootsArg, string[] protectedAppDirsArg, string[] protectedBundlesArg,
        Dictionary<string, string> pairings = null) {
        var baseRoots = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        if (protectedRootsArg != null) {
            foreach (string r in protectedRootsArg) { string n = NormalizeDir(r); if (!String.IsNullOrEmpty(n)) baseRoots.Add(n); }
        }
        var baseAppDirs = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        if (protectedAppDirsArg != null) {
            foreach (string d in protectedAppDirsArg) { string n = NormalizeDir(d); if (!String.IsNullOrEmpty(n)) baseAppDirs.Add(n); }
        }
        List<string> keptAppDirs, keptAppVersions;
        var appCandidates = SelectRemovableAppDirs(appRoot, currentAppDir, currentAppVersion, baseRoots, baseAppDirs, out keptAppDirs, out keptAppVersions);
        HashSet<string> allRoots, allApps, allBundles;
        BuildProtectionSets(protectedRootsArg, protectedAppDirsArg, protectedBundlesArg, pairings, keptAppDirs, keptAppVersions,
            out allRoots, out allApps, out allBundles);
        var bundleCandidates = SelectRemovableBundleDirs(bundlesRoot, currentBundleDir, allRoots, allBundles);

        var allCandidates = new List<Tuple<string, bool>>();
        foreach (string p in appCandidates) allCandidates.Add(Tuple.Create(p, true));
        foreach (string p in bundleCandidates) allCandidates.Add(Tuple.Create(p, false));

        var candidatePaths = new List<string>();
        var removed = new List<string>();
        var skipped = new List<string>();
        long totalReclaimable = 0;
        long freedBytes = 0;
        foreach (var item in allCandidates) {
            string path = item.Item1;
            bool isAppDir = item.Item2;
            candidatePaths.Add(path);
            long bytesBefore = MeasureDirectoryBytes(path);
            totalReclaimable += bytesBefore;
            try {
                if (DeleteDirectoryNonRecursiveSafe(path, isAppDir, allRoots)) {
                    removed.Add(path);
                    freedBytes += bytesBefore;
                } else {
                    skipped.Add(path);
                }
            } catch (DirectoryNotFoundException) {
                removed.Add(path);
                freedBytes += bytesBefore;
            } catch (IOException) {
                skipped.Add(path);
            } catch (UnauthorizedAccessException) {
                skipped.Add(path);
            }
        }
        return new CacheCleanSummary {
            CandidateDirs = candidatePaths.Count,
            RemovedDirs = removed.Count,
            SkippedDirs = skipped.Count,
            ReclaimableBytes = totalReclaimable,
            FreedBytes = freedBytes,
            CandidatePaths = candidatePaths.ToArray(),
            RemovedPaths = removed.ToArray(),
            SkippedPaths = skipped.ToArray()
        };
    }
    internal static CacheCleanSummary Inspect(string appRoot, string bundlesRoot, string currentAppDir, string currentAppVersion, string currentBundleDir) {
        string probe = Environment.GetEnvironmentVariable("LOL_PROBE");
        var roots = String.IsNullOrWhiteSpace(probe) ? new string[0] : new[] { probe };
        return InspectWithContext(appRoot, bundlesRoot, currentAppDir, currentAppVersion, currentBundleDir, roots, null, null, null);
    }
    internal static CacheCleanSummary Clean(string appRoot, string bundlesRoot, string currentAppDir, string currentAppVersion, string currentBundleDir) {
        string probe = Environment.GetEnvironmentVariable("LOL_PROBE");
        var roots = String.IsNullOrWhiteSpace(probe) ? new string[0] : new[] { probe };
        return CleanWithContext(appRoot, bundlesRoot, currentAppDir, currentAppVersion, currentBundleDir, roots, null, null, null);
    }
    static void ResolveDefaultRoots(
        out string appRoot, out string bundlesRoot, out string currentAppDir, out string currentVer, out string currentBundleDir,
        out string[] protectedRoots, out string[] protectedAppDirs, out Dictionary<string, string> pairings) {
        string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        appRoot = Path.Combine(local, @"HextechAssistantJD\app");
        bundlesRoot = Path.Combine(local, @"HextechAssistantJD\cache");
        currentAppDir = Program.Root;
        currentVer = Program.CurrentAppVersion();
        currentBundleDir = Program.Bundle;
        var rootsList = new List<string>();
        if (!String.IsNullOrWhiteSpace(Program.Profile)) rootsList.Add(Program.Profile);
        string envProbe = Environment.GetEnvironmentVariable("LOL_PROBE");
        if (!String.IsNullOrWhiteSpace(envProbe)) rootsList.Add(envProbe);
        protectedRoots = rootsList.ToArray();

        var appsList = new List<string>();
        foreach (string linkDir in LeagueAutoStart.ProtectedLinkAppDirs()) appsList.Add(linkDir);
        foreach (string procDir in CollectActiveProcessDirs()) appsList.Add(procDir);
        protectedAppDirs = appsList.ToArray();
        pairings = ReadRuntimePairings();
    }
    internal static CacheCleanSummary InspectDefault() {
        string appRoot, bundlesRoot, currentAppDir, currentVer, currentBundleDir;
        string[] protectedRoots, protectedAppDirs;
        Dictionary<string, string> pairings;
        ResolveDefaultRoots(out appRoot, out bundlesRoot, out currentAppDir, out currentVer, out currentBundleDir,
            out protectedRoots, out protectedAppDirs, out pairings);
        return InspectWithContext(appRoot, bundlesRoot, currentAppDir, currentVer, currentBundleDir,
            protectedRoots, protectedAppDirs, null, pairings);
    }
    internal static CacheCleanSummary CleanDefault() {
        string appRoot, bundlesRoot, currentAppDir, currentVer, currentBundleDir;
        string[] protectedRoots, protectedAppDirs;
        Dictionary<string, string> pairings;
        ResolveDefaultRoots(out appRoot, out bundlesRoot, out currentAppDir, out currentVer, out currentBundleDir,
            out protectedRoots, out protectedAppDirs, out pairings);
        return CleanWithContext(appRoot, bundlesRoot, currentAppDir, currentVer, currentBundleDir,
            protectedRoots, protectedAppDirs, null, pairings);
    }
    internal static string FormatMegabytes(long bytes) {
        double mb = Math.Max(0.0, bytes / (1024.0 * 1024.0));
        return mb.ToString("0.1", System.Globalization.CultureInfo.InvariantCulture) + " MB";
    }
}
[DataContract] internal sealed class RankedPreviewRequest {
    [DataMember] public string scene;
    [DataMember] public double createdAt;
    [DataMember] public double expiresAt;
    [DataMember] public int ttlSeconds;
    [DataMember] public string token;
}

internal sealed class AssistantWindow : Form {
    internal static readonly Color Paper = ColorTranslator.FromHtml("#030508");
    internal static readonly Color Ink = ColorTranslator.FromHtml("#F0E6D2");
    internal static readonly Color Muted = ColorTranslator.FromHtml("#A09B8C");
    internal static readonly Color Line = ColorTranslator.FromHtml("#39342A");
    internal static readonly Color Accent = ColorTranslator.FromHtml("#C8AA6E");
    internal static readonly Color Green = ColorTranslator.FromHtml("#A4D6B2");
    readonly bool preview;
    readonly SkinText title, description;
    bool matchConfirmed, dataUpdateBlocked;
    int? confirmedQueueId;
    string confirmedGameMode;
    bool? confirmedIsCustomGame;
    int? confirmedMapId;
    bool? confirmedIsRankedTest;
    readonly SkinButton primary, settings;
    readonly LeagueSkin skin;
    readonly LeagueTrayMenu trayMenu;
    bool paused;
    bool leagueAutoLaunch, autoLaunchBusy, linkRepair;
    bool autoLaunchEnabled = true, autoExitEnabled = true;
    bool clientSeen, clientExitRequested;
    int absentSamples;
    bool loadingChoiceSettings;
    bool rankedStatusBusy;
    bool rankedLedgerBusy;
    bool cacheCleanerBusy;
    bool autoCacheCleanScheduled;
    bool rankedLedgerEnabled = true;
    bool rankedCustomPracticeEnabled;
    bool rankedSyncActive;
    bool rankedSyncManualBusy;
    string rankedSyncLastState;
    DateTime nextRankedSyncPoll = DateTime.MinValue;
    bool previewWasActive;
    bool rankedSnapshotStale;
    string rankedSnapshotPatch;
    readonly bool isAdmin = Program.IsRunningAsAdministrator();
    bool elevatingRestart;
    const int ActivePulseMs = 600, TrayPulseMs = 2000;
    readonly NotifyIcon tray;
    readonly System.Windows.Forms.Timer pulse;
    readonly ToolTip tips;
    readonly OwnedJob job = new OwnedJob();
    readonly OwnedJob perfJob = new OwnedJob();
    readonly System.Windows.Forms.Timer perfTimer = new System.Windows.Forms.Timer { Interval = 5000 };
    Process perfWorker;
    DateTime nextPerfStart = DateTime.MinValue;
    double displayedPerfWall = -1;
    readonly object helperGate = new object();
    static readonly System.Drawing.Text.PrivateFontCollection uiFonts = LoadUiFonts();
    Process supervisor;
    bool closing, allowClose, busy, running, exitRequested;
    string screen = "checking", lastSignature;
    double lastHealth;
    int stable;
    DateTime startedAt, faultSince;
    CheckResult environment;
    bool updatingData;
    bool checkingVersion, manualVersionCheck;
    int updaterConfigGeneration;
    Version pendingRelease;
    AssistantUpdate.ReleaseInfo latestPrivateRelease;
    AssistantUpdate.DownloadResult stagedPrivateUpdate;
    bool downloadingUpdate;
    bool updaterInMatchState;
    string lastUpdaterMessage;
    bool lastUpdaterIsError;
    bool lastUpdaterHighlight;
    DateTime nextDataCheck=DateTime.MinValue;
    DateTime nextFrameCheck = DateTime.MinValue;
    DateTime nextWindowModeCheck, nextConfigLookup;
    bool checkingWindowMode;
    string gameConfig;
    IntPtr leagueClient;
    uint leagueClientPid;
    string lastFrameMeasurement;
    internal const int DesignWidth = 1120, DesignHeight = 640;
    // Centred over the client, leave 1/16 of its size visible on each side.
    const double DesktopScale = 9.0 / 8.0;

    internal AssistantWindow(bool visualPreview) {
        preview = visualPreview;
        Text = "海克斯助手";
        BackColor = Paper;
        AutoScaleMode = AutoScaleMode.None;
        FormBorderStyle = FormBorderStyle.None;
        HandleCreated += delegate {
            try { int rounded = 2; Native.DwmSetWindowAttribute(Handle,33,ref rounded,4); }
            catch (DllNotFoundException) { } catch (EntryPointNotFoundException) { }
        };
        Size leagueSize = visualPreview ? Size.Empty : LeagueClientSize();
        Screen target = Screen.FromHandle(leagueSize.IsEmpty ? Native.GetForegroundWindow() : leagueClient);
        double openingDpi = MonitorScale(target);
        ClientSize = WindowSize(target.WorkingArea, openingDpi, leagueSize);
        RecordFrame(leagueSize, ClientSize, openingDpi);
        StartPosition = FormStartPosition.Manual;
        Location = new Point(target.WorkingArea.Left + (target.WorkingArea.Width - ClientSize.Width) / 2,
                             target.WorkingArea.Top + (target.WorkingArea.Height - ClientSize.Height) / 2);
        MaximizeBox = false; DoubleBuffered = true;
        skin = new LeagueSkin();
        Icon = skin.AppIcon;
        title = skin.Title; description = skin.Description;
        primary = skin.Primary; settings = skin.Settings;
        var host = new System.Windows.Forms.Integration.ElementHost { Dock = DockStyle.Fill, Child = skin.ScaledSurface(), BackColor=Paper, BackColorTransparent=false };
        Controls.Add(host);
        primary.View.Click += delegate { PrimaryAction(); };
        settings.View.Click += delegate {
            try { Process.Start(new ProcessStartInfo("ms-settings:regionlanguage") { UseShellExecute = true }); }
            catch (Exception error) { Program.Log("settings: " + error.Message); SetScreen("error"); }
        };
        skin.Minimize.Click += delegate { HideToTray(); };
        skin.Close.Click += delegate { HideToTray(); };
        skin.CheckAppUpdate.Click += delegate { CheckVersion(true); };
        skin.OpenReleaseAction.Click += delegate { OpenUpdaterPanel(true); };
        skin.UpdaterSaveConfigButton.Click += delegate { SaveUpdaterConfig(); };
        skin.UpdaterClearTokenButton.Click += delegate { ClearUpdaterToken(); };
        skin.UpdaterCheckButton.Click += delegate { CheckVersion(true); };
        skin.UpdaterDownloadButton.Click += async delegate { await DownloadPrivateUpdateAsync(); };
        skin.UpdaterRestartButton.Click += delegate { ApplyStagedUpdateAndRestart(); };
        skin.NavStatus.Click += delegate { nextConfigLookup = nextWindowModeCheck = DateTime.MinValue; };
        Activated += delegate {
            nextWindowModeCheck = DateTime.MinValue;
            if (String.IsNullOrEmpty(gameConfig)) nextConfigLookup = DateTime.MinValue;
        };
        skin.Caption.MouseLeftButtonDown += delegate {
            Native.ReleaseCapture(); Native.SendMessage(Handle, 0xA1, new IntPtr(2), IntPtr.Zero);
        };
        skin.NavSettings.Click += delegate {
            ShowChoiceSettings(ReadShortcutSettings());
        };
        skin.NavRanked.Click += delegate {
            ShowChoiceSettings(ReadShortcutSettings());
        };
        skin.NavRankedLedger.Click += async delegate {
            await RefreshRankedLedgerDashboard(false);
        };
        skin.RankedLedgerRefresh.Click += async delegate {
            await RefreshRankedLedgerDashboard(true);
        };
        skin.NavRankedPreview.Click += async delegate {
            await RefreshRankedDataStatus();
        };
        skin.CleanOldCacheButton.Click += async delegate {
            await CleanOldCacheAsync();
        };
        skin.RankedClearLedger.Click += async delegate {
            await ClearRankedLedger();
        };
        skin.RankedSyncNow.Click += async delegate {
            await ToggleRankedSync();
        };
        skin.PreviewRankedBp.Click += delegate {
            TriggerRankedPreview("bp", "选人界面");
        };
        skin.PreviewRankedLoading.Click += delegate {
            TriggerRankedPreview("loading", "加载界面");
        };
        skin.PreviewRankedIngame.Click += delegate {
            TriggerRankedPreview("ingame", "局内界面");
        };
        skin.PreviewRankedStop.Click += delegate {
            TriggerRankedPreview("none", null);
        };
        skin.SetRuntimePrivilege(isAdmin);
        skin.RestartAsAdmin.Click += delegate { RequestElevatedRestart(); };
        skin.RankedRestartAsAdmin.Click += delegate { RequestElevatedRestart(); };
        skin.ChangePreference = SavePreference;
        skin.NavChoiceLight.Click += delegate { ShowChoiceSettings(ReadShortcutSettings()); };
        skin.NavGameBadge.Click += delegate { ShowChoiceSettings(ReadShortcutSettings()); };
        foreach(var option in new [] {skin.PortraitOnCards,skin.HoverBlueEdge,skin.RecommendationSound,skin.DraftRankFrame}) {
            option.Checked += SaveChoiceSettings;
            option.Unchecked += SaveChoiceSettings;
        }
        skin.DraftRankFrameWidth.ValueChanged += SaveChoiceSettings;
        skin.NavAutoLaunch.Click += async delegate {
           
            skin.ShowPage("autolaunch");
            RefreshUpdaterPanelState();
            await Task.WhenAll(UpdateAutoLaunch(null), RefreshCacheCleanerSummaryAsync());
        };
        skin.AutoLaunchToggle.Click += async delegate { await UpdateAutoLaunch(skin.AutoLaunchToggle.IsChecked == true); };
        skin.AutoLaunchDetect.Click += async delegate {
            await Task.WhenAll(UpdateAutoLaunch(linkRepair ? (bool?)true : null), CheckAndStart(false, true));
        };
        skin.AutoExitToggle.Click += async delegate { await UpdateAutoLaunch(null, skin.AutoExitToggle.IsChecked == true); };
        skin.Pause.Click += async delegate { await TogglePause(); };
        skin.OcrAction.Click += async delegate {
           
            bool install = screen == "missing" || screen == "cancelled" || screen == "denied" || screen == "download" || screen == "failed";
            await CheckAndStart(install, true);
        };
        SetUpCardLayouts();
        tips = new ToolTip();
        tray = new NotifyIcon { Icon = Icon, Text = "海克斯助手 · 正在准备", Visible = !preview };
        trayMenu=new LeagueTrayMenu(delegate { RestoreWindow(); },TogglePause,
            delegate { exitRequested=true;Close(); });
        // This bridge never paints: it forwards native tray mouse/keyboard
        // menu activation after the canceled WinForms opening has unwound.
        var trayBridge=new ContextMenuStrip();
        trayBridge.Items.Add(new ToolStripMenuItem("海克斯助手"));
        trayBridge.Opening+=delegate(object sender,System.ComponentModel.CancelEventArgs e) {
            e.Cancel=true;
            var anchor=TrayPopupAnchor.Capture(tray);
            if(!closing)BeginInvoke((Action)delegate {if(!closing)trayMenu.OpenFromTray(anchor);});
        };
        tray.ContextMenuStrip=trayBridge;
        tray.MouseClick += delegate(object sender, MouseEventArgs e) { if (e.Button == MouseButtons.Left) RestoreWindow(); };
        pulse = new System.Windows.Forms.Timer { Interval = ActivePulseMs };
        pulse.Tick += delegate {
            if (!closing && Program.UpgradeExitRequest != null && Program.UpgradeExitRequest.WaitOne(0)) {
                var req = Program.ReadTakeoverRequest();
                int myPid = Process.GetCurrentProcess().Id;
                if (!Program.IsTakeoverRequestValid(req, myPid, DateTime.UtcNow.Ticks, Program.Alive)) {
                    Program.Log("desktop takeover ignored: stale, expired, or requester not alive");
                } else if (IsMatchActiveForUpdate()) {
                    Program.WriteTakeoverReply(req.RequestId, "rejected_in_match");
                    Program.Log("desktop takeover deferred: active match protection triggered for req=" + req.RequestId);
                } else {
                    Program.WriteTakeoverReply(req.RequestId, "accepted");
                    Program.Log("desktop exit: newer/elevated version requested takeover req=" + req.RequestId);
                    exitRequested = true;
                    Close();
                    return;
                }
            }
            if (!closing) RefreshProcessPresence((DateTime.UtcNow-new DateTime(1970,1,1)).TotalSeconds);
            if (Program.ShowRequest != null && Program.ShowRequest.WaitOne(0)) RestoreWindow();
            if (!closing && Visible && WindowState == FormWindowState.Normal && DateTime.UtcNow >= nextFrameCheck) RefreshFrame();
            if (!closing && running) RefreshHealth();
            else if (!closing) UpdateGameState((DateTime.UtcNow-new DateTime(1970,1,1)).TotalSeconds);
            if (!closing && !exitRequested) RefreshReleaseNotice();
            if (!closing && !exitRequested) RefreshStagedUpdateMatchGuard();
            if (!closing && Visible && WindowState == FormWindowState.Normal && skin.CurrentPage=="status")
                RefreshWindowMode();
            if (!preview && !closing && (rankedSyncActive || (Visible && skin.CurrentPage == "ranked-preview")))
                PollRankedSyncStatus();
            if(!preview&&!closing&&(running||paused)&&!busy) MaybeUpdateData();
        };
        if (!preview) pulse.Start();
        Resize += delegate { if (WindowState == FormWindowState.Minimized) HideToTray(); else Arrange(); };
        FormClosing += OnClosing;
        skin.NavPerformance.Click += delegate { UpdatePerfSubscription(); };
        ((System.Windows.FrameworkElement)skin.View.FindName("PerformanceView")).IsVisibleChanged += delegate { UpdatePerfSubscription(); };
        skin.PerfContinue.Click += delegate { UpdatePerfSubscription(); };
        VisibleChanged += delegate {
            SyncPulseInterval();
            UpdatePerfSubscription();
            if (Visible && !closing && !preview) skin.PrepareLibrary();
        };
        perfTimer.Tick += delegate { RefreshPerformance(); };
        Shown += async delegate {
            if (preview) return;
            ScheduleAutoCacheCleanup();
            if (leagueAutoLaunch) await UpdateAutoLaunch(null);
            else {
                StartupNotification.Notify(this, false, false);
                CheckVersion(false);
                await Task.WhenAll(CheckAndStart(false), UpdateAutoLaunch(null, null, true));
            }
        };
        SetScreen("checking"); Arrange();
        RefreshDataLabel(null);
        RefreshUpdaterPanelState();
        var initSettings = ReadShortcutSettings();
        rankedLedgerEnabled = initSettings.rankedLedger;
        rankedCustomPracticeEnabled = initSettings.rankedCustomPractice;
        rankedSnapshotPatch = QuickRankedSnapshotPatch();
    }
    void SyncPulseInterval() {
        if (pulse == null || closing || IsDisposed) return;
        int want = Visible ? ActivePulseMs : TrayPulseMs;
        if (pulse.Interval != want) pulse.Interval = want;
    }
    internal void BeginBackgroundLaunch() {
        leagueAutoLaunch = true;
        clientSeen = true;
        ShowInTaskbar = false;
        SyncPulseInterval();
        if (!IsHandleCreated) CreateHandle();
        BeginInvoke((MethodInvoker)(async delegate {
            if (closing || IsDisposed) return;
            ScheduleAutoCacheCleanup();
            StartupNotification.Notify(this, false, true);
            CheckVersion(false);
            await CheckAndStart(false);
        }));
    }
    // Both startup paths run on the UI thread. A manual click while the startup
    // request is pending asks for its result without starting a second request.
    bool IsMatchActiveForUpdate() {
        if (gamePresent || dataUpdateBlocked) return true;
        double now = (DateTime.UtcNow - new DateTime(1970, 1, 1)).TotalSeconds;
        double startedUnix = startedAt == DateTime.MinValue ? 0 : (startedAt - new DateTime(1970, 1, 1)).TotalSeconds;
        return AssistantUpdate.IsMatchActive(false, Path.Combine(Program.Output, "states.jsonl"), now, startedUnix);
    }
    void RefreshUpdaterPanelState(bool clearTokenBox = false) {
        if (closing || IsDisposed) return;
        var cfg = AssistantUpdate.LoadConfig();
        bool hasToken = cfg.HasProtectedToken && !String.IsNullOrWhiteSpace(cfg.ReadToken());
        skin.SetUpdaterConfigState(cfg.EffectiveRepo, hasToken, clearTokenBox);
        bool inMatch = IsMatchActiveForUpdate();
        updaterInMatchState = inMatch;
        if (stagedPrivateUpdate != null && !AssistantUpdate.IsStagedUpdateEligible(stagedPrivateUpdate, cfg.EffectiveRepo, hasToken, latestPrivateRelease)) {
            stagedPrivateUpdate = null;
        }
        bool hasStaged = AssistantUpdate.IsStagedUpdateEligible(stagedPrivateUpdate, cfg.EffectiveRepo, hasToken, latestPrivateRelease);
        bool hasAvailable = latestPrivateRelease != null && latestPrivateRelease.Version != null
            && (String.IsNullOrWhiteSpace(latestPrivateRelease.Repo)
                || String.Equals(latestPrivateRelease.Repo, cfg.EffectiveRepo, StringComparison.OrdinalIgnoreCase));
        string msg = lastUpdaterMessage;
        bool isErr = lastUpdaterIsError;
        bool hi = lastUpdaterHighlight;
        if (hasStaged) {
            msg = inMatch
                ? ("新版 " + stagedPrivateUpdate.Version + " 已校验就绪 · 对局中已暂缓，局外点击「重启并更新」")
                : ("新版 " + stagedPrivateUpdate.Version + " 已校验就绪，点击「重启并更新」完成升级");
            isErr = false;
            hi = !inMatch;
        } else if (String.IsNullOrWhiteSpace(msg)) {
            msg = hasToken
                ? ("当前版本 " + (skin.VersionLabel ?? "预览版") + " · 已配置可选 GitHub 口令，可随时检查更新")
                : ("当前版本 " + (skin.VersionLabel ?? "预览版") + " · 公开版免口令即可检查并下载更新");
            isErr = false;
            hi = false;
        }
        skin.SetUpdaterStatus(msg, isErr, hi, checkingVersion, downloadingUpdate,
            !hasStaged && hasAvailable, hasStaged && !inMatch, hasStaged && inMatch);
    }
    void RefreshStagedUpdateMatchGuard() {
        if (stagedPrivateUpdate == null || !stagedPrivateUpdate.Succeeded) return;
        bool inMatch = IsMatchActiveForUpdate();
        if (inMatch != updaterInMatchState) RefreshUpdaterPanelState();
    }
    void SaveUpdaterConfig() {
        if (preview || closing || downloadingUpdate) return;
        string repo = skin.UpdaterRepoBox.Text;
        string newToken = skin.UpdaterTokenBox.Password;
        try {
            var saved = AssistantUpdate.SaveConfig(repo, newToken, true, true);
            updaterConfigGeneration++;
            stagedPrivateUpdate = null;
            latestPrivateRelease = null;
            pendingRelease = null;
            skin.ShowVersionResult(new AssistantUpdate.Result(""), false, false);
            bool hasToken = saved.HasProtectedToken && !String.IsNullOrWhiteSpace(saved.ReadToken());
            lastUpdaterMessage = hasToken ? "配置已加密保存，请重新点击「检查更新」验证连接。" : "仓库地址已保存，公开仓库免口令即可检查更新。";
            lastUpdaterIsError = false;
            lastUpdaterHighlight = hasToken;
            Program.Log("assistant updater config saved: repo=" + saved.EffectiveRepo + " hasToken=" + hasToken);
            RefreshUpdaterPanelState(true);
        } catch (ArgumentException ex) {
            lastUpdaterMessage = ex.Message;
            lastUpdaterIsError = true;
            lastUpdaterHighlight = false;
            RefreshUpdaterPanelState(false);
        } catch (Exception ex) {
            Program.Log("assistant updater config save failed: " + ex.GetType().Name);
            lastUpdaterMessage = "保存配置失败，请稍后重试。";
            lastUpdaterIsError = true;
            lastUpdaterHighlight = false;
            RefreshUpdaterPanelState(false);
        }
    }
    void ClearUpdaterToken() {
        if (preview || closing || downloadingUpdate) return;
        try {
            AssistantUpdate.ClearToken();
            updaterConfigGeneration++;
            stagedPrivateUpdate = null;
            latestPrivateRelease = null;
            pendingRelease = null;
            lastUpdaterMessage = "已清除本机保存的 GitHub 口令（公开仓库仍可直接检查更新）。";
            lastUpdaterIsError = false;
            lastUpdaterHighlight = false;
            skin.ShowVersionResult(new AssistantUpdate.Result(""), false, false);
            Program.Log("assistant updater token cleared");
            RefreshUpdaterPanelState(true);
        } catch (Exception ex) {
            Program.Log("assistant updater token clear failed: " + ex.GetType().Name);
            lastUpdaterMessage = "清除口令失败，请稍后重试。";
            lastUpdaterIsError = true;
            lastUpdaterHighlight = false;
            RefreshUpdaterPanelState(false);
        }
    }
    async void OpenUpdaterPanel(bool autoStartDownload) {
        if (closing || IsDisposed) return;
        RestoreWindow();
        skin.ShowPage("autolaunch");
        RefreshUpdaterPanelState();
        if (autoStartDownload && stagedPrivateUpdate == null && latestPrivateRelease != null && !downloadingUpdate) {
            await DownloadPrivateUpdateAsync();
        }
    }
    async void CheckVersion(bool manual) {
        if (closing || exitRequested || IsDisposed) return;
        if (manual) {
            manualVersionCheck = true;
            skin.BeginVersionCheck();
            lastUpdaterMessage = "正在检查更新…";
            lastUpdaterIsError = false;
            lastUpdaterHighlight = false;
            RefreshUpdaterPanelState();
        }
        if (checkingVersion) return;
        checkingVersion = true;
        int capturedGen = updaterConfigGeneration;
        string label = skin.VersionLabel;
        bool isManual = manualVersionCheck;
        AssistantUpdate.Result result = null;
        try {
            result = await Task.Run(() => AssistantUpdate.Inspect(label, isManual));
        } catch (Exception ex) {
            Program.Log("assistant update inspect error: " + ex.Message);
            result = new AssistantUpdate.Result(AssistantUpdate.Failure(ex, false), isError: true);
        } finally {
            checkingVersion = false;
        }
        if (closing || exitRequested || IsDisposed) return;
        if (capturedGen != updaterConfigGeneration) {
            manualVersionCheck = false;
            RefreshUpdaterPanelState();
            return;
        }
        if (result.SkippedNoToken && !manualVersionCheck) {
            manualVersionCheck = false;
            RefreshUpdaterPanelState();
            return;
        }
        Program.Log("assistant update " + (manualVersionCheck ? "manual" : "startup") + " " + label + " | " + result.Message);
        var cfg = AssistantUpdate.LoadConfig();
        bool hasToken = cfg.HasProtectedToken && !String.IsNullOrWhiteSpace(cfg.ReadToken());
        if (result.Available != null && result.Release != null) {
            latestPrivateRelease = result.Release;
            if (stagedPrivateUpdate != null && !AssistantUpdate.IsStagedUpdateEligible(stagedPrivateUpdate, cfg.EffectiveRepo, hasToken, result.Release))
                stagedPrivateUpdate = null;
        } else if (!result.IsError && !result.NeedsToken) {
            latestPrivateRelease = null;
            if (stagedPrivateUpdate != null && !AssistantUpdate.IsStagedUpdateEligible(stagedPrivateUpdate, cfg.EffectiveRepo, hasToken, null))
                stagedPrivateUpdate = null;
        }
        bool stagedReady = AssistantUpdate.IsStagedUpdateEligible(stagedPrivateUpdate, cfg.EffectiveRepo, hasToken, result.Release)
            && result.Available != null && stagedPrivateUpdate.Version == result.Available;
        skin.ShowVersionResult(result, manualVersionCheck, stagedReady);
        lastUpdaterMessage = result.Message;
        lastUpdaterIsError = result.IsError || result.NeedsToken;
        lastUpdaterHighlight = !result.IsError && !result.NeedsToken && result.Available != null;
        RefreshUpdaterPanelState();
        pendingRelease = manualVersionCheck ? null : result.Available;
        manualVersionCheck = false;
    }
    async Task DownloadPrivateUpdateAsync() {
        if (preview || closing || exitRequested || downloadingUpdate) return;
        if (latestPrivateRelease == null) {
            CheckVersion(true);
            return;
        }
        var cfg = AssistantUpdate.LoadConfig();
        string token = cfg.ReadToken();
        int capturedGen = updaterConfigGeneration;
        var release = latestPrivateRelease;
        downloadingUpdate = true;
        try {
            lastUpdaterMessage = "正在下载并校验新版 " + release.Version + "…";
            lastUpdaterIsError = false;
            lastUpdaterHighlight = false;
            RefreshUpdaterPanelState();
            skin.SetUpdaterProgress(0, release.ExeAsset != null ? release.ExeAsset.Size : 0);
            Action<long, long> onProgress = delegate(long readBytes, long totalBytes) {
                if (closing || IsDisposed) return;
                try {
                    BeginInvoke((MethodInvoker)delegate {
                        if (!closing && !IsDisposed && downloadingUpdate)
                            skin.SetUpdaterProgress(readBytes, totalBytes);
                    });
                } catch (InvalidOperationException) { }
            };
            var dl = await Task.Run(() => AssistantUpdate.DownloadAndVerify(release, token, null, onProgress));
            if (closing || exitRequested || IsDisposed) return;
            if (capturedGen != updaterConfigGeneration) {
                Program.Log("assistant update download discarded due to config change");
                return;
            }
            Program.Log("assistant update download " + release.Version + " | ok=" + dl.Succeeded + " | " + dl.Message);
            if (dl.Succeeded) {
                stagedPrivateUpdate = dl;
                skin.ShowVersionResult(new AssistantUpdate.Result(dl.Message, dl.Version, release), false, true);
            } else {
                lastUpdaterMessage = dl.Message;
                lastUpdaterIsError = true;
                lastUpdaterHighlight = false;
            }
        } catch (Exception ex) {
            Program.Log("assistant update download exception: " + ex.Message);
            if (!closing && !IsDisposed) {
                lastUpdaterMessage = AssistantUpdate.Failure(ex, true);
                lastUpdaterIsError = true;
                lastUpdaterHighlight = false;
            }
        } finally {
            downloadingUpdate = false;
            if (!closing && !IsDisposed) RefreshUpdaterPanelState();
        }
    }
    void ApplyStagedUpdateAndRestart() {
        if (preview || closing || exitRequested || downloadingUpdate) return;
        var cfg = AssistantUpdate.LoadConfig();
        bool hasToken = cfg.HasProtectedToken && !String.IsNullOrWhiteSpace(cfg.ReadToken());
        if (!AssistantUpdate.IsStagedUpdateEligible(stagedPrivateUpdate, cfg.EffectiveRepo, hasToken, latestPrivateRelease)) {
            stagedPrivateUpdate = null;
            lastUpdaterMessage = "更新来源已变更，请重新检查并下载更新。";
            lastUpdaterIsError = true;
            lastUpdaterHighlight = false;
            RefreshUpdaterPanelState();
            return;
        }
        if (IsMatchActiveForUpdate()) {
            RefreshUpdaterPanelState();
            return;
        }
        string verifiedSha;
        if (!AssistantUpdate.VerifyFileIntegrity(stagedPrivateUpdate.FilePath, 0, stagedPrivateUpdate.Sha256, out verifiedSha)) {
            stagedPrivateUpdate = null;
            lastUpdaterMessage = "安装文件校验失效，请重新下载。";
            lastUpdaterIsError = true;
            lastUpdaterHighlight = false;
            RefreshUpdaterPanelState();
            return;
        }
        try {
            // UseShellExecute = false invokes CreateProcessW directly, preserving the current
            // administrator token seamlessly when already elevated (without extra UAC prompts),
            // while DesktopApp.manifest remains asInvoker for standard non-WeGame users.
            var info = new ProcessStartInfo(stagedPrivateUpdate.FilePath) {
                WorkingDirectory = Path.GetDirectoryName(stagedPrivateUpdate.FilePath),
                UseShellExecute = false
            };
            using (var next = Process.Start(info)) {
                if (next == null) throw new IOException("未能启动新版程序");
            }
            Program.Log("assistant update handover: launched " + stagedPrivateUpdate.Version
                + " elevated=" + isAdmin);
            exitRequested = true;
            Close();
        } catch (Exception ex) {
            Program.Log("assistant update handover failed: " + ex.Message);
            lastUpdaterMessage = "无法启动新版安装包，请稍后重试。";
            lastUpdaterIsError = true;
            lastUpdaterHighlight = false;
            RefreshUpdaterPanelState();
        }
    }
    void RefreshReleaseNotice() {
        if (gamePresent || dataUpdateBlocked || (clientPresent && (busy || (running && screen != "ready")))) {
            StartupNotification.HideRelease();
            return;
        }
        if (pendingRelease == null || StartupNotification.IsShowing) return;
        StartupNotification.NotifyRelease(this, pendingRelease, delegate { OpenUpdaterPanel(false); });
        pendingRelease = null;
    }
    internal void OnClientExited() {
        try {
            BeginInvoke((MethodInvoker)delegate {
                if (closing || IsDisposed || !leagueAutoLaunch) return;
                // Give a restarting client or a still-running game time to take over.
                nextPresenceCheck = 0;
                RefreshProcessPresence((DateTime.UtcNow-new DateTime(1970,1,1)).TotalSeconds);
            });
        } catch (Exception error) {
            Program.Log("league auto-exit check: " + error.Message);
        }
    }
    void ReadLinkPreferences() {
        // Keep the last known choices when Windows cannot report the task state.
        try { autoLaunchEnabled = LeagueAutoStart.WantsClient(); }
        catch (Exception error) { Program.Log("launch preference: " + error.Message); }
        try { autoExitEnabled = LeagueAutoStart.IsExitWithLeagueEnabled(); }
        catch (Exception error) { Program.Log("exit preference: " + error.Message); }
    }
    async Task UpdateAutoLaunch(bool? request, bool? exitRequest = null, bool showIssue = false) {
        if (preview || closing || autoLaunchBusy) return;
        autoLaunchBusy = true;
        skin.AutoLaunchToggle.IsEnabled = false;
        skin.AutoLaunchDetect.IsEnabled = false;
        skin.AutoExitToggle.IsEnabled = false;
        ReadLinkPreferences();
        skin.AutoExitStatus(exitRequest ?? autoExitEnabled);
        skin.AutoLaunchStatus(request ?? autoLaunchEnabled, "正在定位 LeagueClient.exe…", false, "正在核验");
        string image = null;
        try {
            var status = await Task.Run(delegate {
                if (exitRequest.HasValue) LeagueAutoStart.SetExitWithLeague(exitRequest.Value);
                image = LeagueAutoStart.ClientImage();
                var link = LeagueAutoStart.SyncLink(request, image);
                return Tuple.Create(link, LeagueAutoStart.IsExitWithLeagueEnabled());
            });
            autoLaunchEnabled = status.Item1.Enabled;
            autoExitEnabled = status.Item2;
            if (!closing && !IsDisposed) {
                linkRepair = status.Item1.Repair;
                skin.AutoLaunchDetect.Content = linkRepair ? "恢复联动" : "重新检测";
                System.Windows.Automation.AutomationProperties.SetName(skin.AutoLaunchDetect,(string)skin.AutoLaunchDetect.Content);
                skin.AutoLaunchStatus(autoLaunchEnabled, image, linkRepair, status.Item1.Text);
                skin.AutoExitStatus(autoExitEnabled);
                if (showIssue && linkRepair) { skin.ShowPage("autolaunch"); }
            }
        } catch (Exception error) {
            Program.Log("league autostart: " + error.Message);
            if (!closing && !IsDisposed) {
                ReadLinkPreferences();
                linkRepair = autoLaunchEnabled;
                if (showIssue) { skin.ShowPage("autolaunch"); }
                skin.AutoLaunchStatus(autoLaunchEnabled, image, true,
                    error is InvalidOperationException ? error.Message : "绑定未核实，请重新检测");
                skin.AutoExitStatus(autoExitEnabled);
            }
        } finally {
            autoLaunchBusy = false;
            if (!closing && !IsDisposed) {
                skin.AutoLaunchToggle.IsEnabled = true;
                skin.AutoLaunchDetect.IsEnabled = true;
                skin.AutoExitToggle.IsEnabled = true;
            }
        }
    }
    internal static Font UiFont(float size, FontStyle weight) {
        if (uiFonts.Families.Length > 0) return new Font(uiFonts.Families[0], size * 96f / 72f, weight, GraphicsUnit.Pixel);
        return new Font("Microsoft YaHei UI", size * 96f / 72f, weight, GraphicsUnit.Pixel);
    }
    static System.Drawing.Text.PrivateFontCollection LoadUiFonts() {
        var fonts = new System.Drawing.Text.PrivateFontCollection();
        foreach (string name in new string[] { "DesktopUI-Regular.ttf", "DesktopUI-Semibold.ttf" }) {
            string path = Path.Combine(Program.Bundle, @"resources\desktop", name);
            if (File.Exists(path)) fonts.AddFontFile(path);
        }
        return fonts;
    }
    internal static double ContentScale(double logicalWidth, double logicalHeight) {
        return Math.Min(logicalWidth / DesignWidth, logicalHeight / DesignHeight);
    }
    internal static Size WindowSize(Rectangle work, double dpiScale, Size client = default(Size)) {
        bool useClient = client.Width > 0 && client.Height > 0;
        // The League client is measured in physical pixels. Apply DPI only to the fallback.
        double width = (useClient ? client.Width : DesignWidth * dpiScale) * DesktopScale;
        double height = (useClient ? client.Height : DesignHeight * dpiScale) * DesktopScale;
        int margin = useClient ? 0 : (int)Math.Round(48 * dpiScale);
        int roomX = Math.Max(1, work.Width - margin), roomY = Math.Max(1, work.Height - margin);
        double fit = Math.Min(1.0, Math.Min(roomX / width, roomY / height));
        return new Size(Math.Max(1, (int)Math.Round(width * fit)), Math.Max(1, (int)Math.Round(height * fit)));
    }
    static Size ReadClientSize(IntPtr window, uint expectedPid) {
        TrayNative.Rect bounds;
        uint actualPid;
        if (window == IntPtr.Zero || !TrayNative.IsWindowVisible(window) || Native.IsIconic(window)
            || Native.GetWindowThreadProcessId(window, out actualPid) == 0 || expectedPid != actualPid
            || !Native.GetClientRect(window, out bounds)) return Size.Empty;
        Size size = bounds.DrawingRect.Size;
        return size.Width >= 500 && size.Height >= 300 ? size : Size.Empty;
    }
    Size LeagueClientSize() {
        Size cached = ReadClientSize(leagueClient, leagueClientPid);
        if (!cached.IsEmpty) return cached;
        leagueClient = IntPtr.Zero;
        // Only the launcher client owns this size. Game, WeGame and overlay
        // windows may be larger or fullscreen and are separate surfaces.
        foreach (string name in new[] {"LeagueClientUx", "LeagueClientUxRender"}) {
            var owners = new HashSet<uint>();
            foreach (var process in Process.GetProcessesByName(name))
                using (process) { owners.Add((uint)process.Id); }
            if (owners.Count == 0) continue;
            long bestArea = 0;
            TrayNative.EnumWindows(delegate(IntPtr window, IntPtr arg) {
                uint pid;
                if (Native.GetWindowThreadProcessId(window, out pid) == 0 || !owners.Contains(pid)
                    || Native.GetWindow(window, 4) != IntPtr.Zero) return true;
                Size candidate = ReadClientSize(window, pid);
                long area = (long)candidate.Width * candidate.Height;
                if (area > bestArea) {
                    cached = candidate; bestArea = area; leagueClient = window; leagueClientPid = pid;
                }
                return true;
            }, IntPtr.Zero);
            if (!cached.IsEmpty) break;
        }
        return cached;
    }
    void RefreshFrame() {
        nextFrameCheck = DateTime.UtcNow.AddSeconds(3);
        if (preview || !IsHandleCreated) return;
        Screen monitor = Screen.FromHandle(Handle);
        Rectangle work = monitor.WorkingArea;
        Size client = LeagueClientSize();
        double dpi = MonitorScale(monitor);
        Size target = WindowSize(work, dpi, client);
        if (ClientSize != target || !work.IntersectsWith(Bounds)) {
            int left = Math.Max(work.Left, Math.Min(Left, work.Right - target.Width));
            int top = Math.Max(work.Top, Math.Min(Top, work.Bottom - target.Height));
            Bounds = new Rectangle(new Point(left, top), target);
        }
        RecordFrame(client, ClientSize, dpi);
    }
    void RecordFrame(Size client, Size target, double dpi) {
        if (preview) return;
        string source = client.IsEmpty ? "fallback" : "LeagueClient " + client.Width + "x" + client.Height;
        string measurement = source + " -> " + target.Width + "x" + target.Height + " px, DPI " + Math.Round(dpi * 96);
        if (measurement == lastFrameMeasurement) return;
        Program.Log("desktop frame: " + measurement);
        lastFrameMeasurement = measurement;
    }
    static double MonitorScale(Screen screen) {
        try {
            var point=new TrayNative.Point {x=screen.Bounds.Left+screen.Bounds.Width/2,y=screen.Bounds.Top+screen.Bounds.Height/2};
            uint x,y;
            if(Native.GetDpiForMonitor(TrayNative.MonitorFromPoint(point,2),0,out x,out y)==0&&x>=72)return x/96.0;
        } catch(DllNotFoundException){}catch(EntryPointNotFoundException){}
        return TrayNative.SystemScale();
    }
    void Arrange() { }
    protected override void WndProc(ref Message message) {
        // PerMonitorV2 already provides the correctly sized physical rectangle.
        if(message.Msg==0x02E0&&message.LParam!=IntPtr.Zero) {
            var bounds=(TrayNative.Rect)Marshal.PtrToStructure(message.LParam,typeof(TrayNative.Rect));
            base.WndProc(ref message);Bounds=bounds.DrawingRect;
            if (Visible && !closing && WindowState == FormWindowState.Normal) RefreshFrame();
            return;
        }
        base.WndProc(ref message);
    }

    internal void SetScreen(string value) {
        screen = value; primary.Enabled = true; skin.Status(value, environment != null && environment.ready); settings.Visible = false;
        skin.CanPause(!busy && (running || paused));
        switch (value) {
            case "ready":
                title.Text = ConnectionLabel(null,false,false,false); description.Text = "";
                primary.Text = "收起到托盘"; break;
            case "paused":
                title.Text = "助手已暂停"; description.Text = "继续运行后会自动识别选人和对局。";
                primary.Text = "继续运行"; break;
            case "missing": case "cancelled": case "denied": case "download": case "failed":
                title.Text = value == "missing" ? "需要安装中文识别" : value == "download" ? "下载未完成" : value == "cancelled" ? "安装已取消" : "识别尚未就绪";
                description.Text = value == "missing" ? "由 Windows 下载简体中文识别组件。" : "确认网络和系统权限后可以重试。";
                primary.Text = "安装中文识别"; settings.Visible = true; break;
            case "policy": case "restart":
                title.Text = value == "restart" ? "等待系统重启" : "下载受到限制";
                description.Text = value == "restart" ? "重启后重新打开助手即可。" : "请在 Windows 设置中检查语言组件。";
                primary.Text = "重新检测"; settings.Visible = true; break;
            case "installing":
                title.Text = "正在安装中文识别"; description.Text = "请确认 Windows 权限提示，安装后自动继续。";
                primary.Text = "收起到托盘"; break;
            case "starting": case "recovering":
                title.Text = value == "starting" ? "正在启动助手" : "正在恢复运行";
                description.Text = "正在准备识别与游戏内面板。";
                primary.Text = "收起到托盘"; break;
            case "stopping":
                title.Text = "正在退出"; description.Text = "正在关闭识别与游戏内面板。";
                primary.Text = "正在停止…"; primary.Enabled = false; break;
            case "runtime-error":
                title.Text = "推荐服务未能运行";
                description.Text = "请重新启动推荐服务。";
                primary.Text = "重新启动推荐"; break;
            case "error":
                title.Text = "启动检查未完成";
                description.Text = "暂时无法确认运行环境，可重新检查。";
                primary.Text = "重新检测"; break;
            default:
                title.Text = "正在检测环境"; description.Text = "检测完成后将自动开始运行。";
                primary.Text = "收起到托盘"; break;
        }
        if (!preview && !closing) {
            RefreshProcessPresence((DateTime.UtcNow-new DateTime(1970,1,1)).TotalSeconds);
            if (value=="ready") title.Text=ConnectionLabel(null,false,clientPresent,gamePresent);
        }
        if (value!="ready") {
            matchConfirmed=false;
            confirmedQueueId=null;
            confirmedGameMode=null;
            confirmedIsCustomGame=null;
            confirmedMapId=null;
            confirmedIsRankedTest=null;
            skin.SetHero(null);
            skin.SetRankedRuntimeDetail(null);
            skin.SetWeGameElevationHint(false);
        }
        tray.Text = TrayCaption(title.Text);
        trayMenu.SetState(title.Text,paused,!busy&&(running||paused),value=="ready");
    }
    async void PrimaryAction() {
        if (closing) return;
        if (screen == "paused") { await TogglePause(); return; }
        if (screen == "ready" || screen == "recovering" || screen == "checking" || screen == "starting" || screen == "installing") { HideToTray(); return; }
        if (busy) return;
        if (screen == "runtime-error" && environment != null && environment.ready) { await StartAssistant(); return; }
        bool install = screen == "missing" || screen == "cancelled" || screen == "denied" || screen == "download" || screen == "failed";
        await CheckAndStart(install);
    }
    async Task CheckAndStart(bool install, bool keepPaused = false) {
        if (busy || closing) return;
        busy = true; SetScreen(install ? "installing" : "checking");
        CheckResult result = null;
        string report = Path.Combine(Program.Output, "desktop-check-" + Guid.NewGuid().ToString("N") + ".json");
        long owner = Handle.ToInt64();
        try {
            if (!File.Exists(Program.Python) || !File.Exists(Path.Combine(Program.Bundle, @"mvp\vision\desktop_backend.py")))
                throw new IOException("请先完整解压压缩包，再打开海克斯助手。");
            Directory.CreateDirectory(Program.Output);
            result = await Task.Run(delegate {
                if (closing) return new CheckResult { state = "cancelled" };
                string args = "--report " + Program.Quote(report) + (install ? " --install --owner " + owner.ToString() : "");
                // Servicing is outside the helper Job. Closing our app must not
                // interrupt Windows installing a language capability.
                using (var process = install ? Process.Start(Program.PythonCommand("desktop_backend.py", args)) : job.Start(Program.PythonCommand("desktop_backend.py", args))) {
                    if (install) process.WaitForExit();
                    else if (!process.WaitForExit(65000)) { process.Kill(); throw new TimeoutException("环境检查超时"); }
                    return Program.ReadJson<CheckResult>(report);
                }
            });
        } catch (Exception error) { Program.Log("check: " + error.Message); result = new CheckResult { state = "error" }; }
        finally { try { File.Delete(report); } catch (Exception) { } }
        if (closing || IsDisposed) return;
        busy = false; environment = result;
        if (result != null && result.ready && keepPaused && paused) SetScreen("paused");
        else if (result != null && result.ready && running && supervisor != null && !supervisor.HasExited) SetScreen("ready");
        else if (result != null && result.ready) await StartAssistant();
        else SetScreen(result == null ? "error" : result.state ?? "error");
    }
    // A PID can refer to a new process after a crash or reboot. Never signal
    // an older portable assistant until its original process has been identified.
    internal static bool PreviousSupervisor(string pidPath, int pid) {
        if (pid <= 0 || !File.Exists(pidPath)) return false;
        try {
            DateTime written = File.GetLastWriteTimeUtc(pidPath);
            using (var process = Process.GetProcessById(pid)) {
                if (process.HasExited || process.StartTime.ToUniversalTime() > written) return false;
                string executable = process.MainModule.FileName;
                string name = Path.GetFileNameWithoutExtension(executable);
                if (!String.Equals(name,"python",StringComparison.OrdinalIgnoreCase)
                    && !String.Equals(name,"pythonw",StringComparison.OrdinalIgnoreCase)) return false;
                var folder = new DirectoryInfo(Path.GetDirectoryName(executable));
                if (folder.Parent == null || folder.Parent.Parent == null ||
                    !folder.Name.Equals("python",StringComparison.OrdinalIgnoreCase) ||
                    !folder.Parent.Name.Equals("runtime",StringComparison.OrdinalIgnoreCase) ||
                    !File.Exists(Path.Combine(folder.Parent.Parent.FullName,@"mvp\vision\start.py"))) return false;
                return !process.HasExited && File.GetLastWriteTimeUtc(pidPath)==written &&
                       File.ReadAllText(pidPath).Trim()==pid.ToString();
            }
        } catch (ArgumentException) { return false; }
          catch (InvalidOperationException) { return false; }
          catch (FileNotFoundException) { return false; }
    }
    async Task StartAssistant() {
        if (closing || busy) return;
        paused = false; busy = true; SetScreen("starting");
        try {
            // Cooperate with an older portable run through its own STOP contract.
            // Never kill an arbitrary PID that might have been reused.
            await Task.Run(delegate {
                string pidPath = Path.Combine(Program.Output, "assistant.pid");
                int old;
                if (File.Exists(pidPath) && Int32.TryParse(File.ReadAllText(pidPath).Trim(), out old) && PreviousSupervisor(pidPath, old)) {
                    File.WriteAllText(Path.Combine(Program.Output, "STOP"), "");
                    var until = DateTime.UtcNow.AddSeconds(8);
                    while (PreviousSupervisor(pidPath, old) && DateTime.UtcNow < until) Thread.Sleep(100);
                    if (PreviousSupervisor(pidPath, old)) throw new IOException("上一个助手尚未退出，请稍后重试。");
                }
            });
            if (closing) return;
            Directory.CreateDirectory(Program.Output);
            supervisor = job.Start(Program.PythonCommand("start.py", ""));
            startedAt = faultSince = DateTime.UtcNow;
            lastSignature = null; lastHealth = 0; stable = 0; running = true;
            Program.Log("supervisor started: " + supervisor.Id);
        } catch (Exception error) { Program.Log("start: " + error.Message); running = false; SetScreen("runtime-error"); }
        finally { busy = false; }
    }
    void RefreshHealth() {
        try {
            if (supervisor == null || supervisor.HasExited) { FailRuntime(); return; }
            var health = Program.ReadJson<Health>(Path.Combine(Program.Output, "assistant-health.json"));
            double now = (DateTime.UtcNow - new DateTime(1970, 1, 1)).TotalSeconds;
            bool good = health.pid == supervisor.Id && health.state == "running" && now - health.wall < 7 && health.workers != null && health.workers.Length == 4;
            var signature = new StringBuilder();
            if (health.workers != null) foreach (var worker in health.workers) {
                good = good && worker.alive && Program.Alive(worker.pid); signature.Append(worker.pid).Append(':');
            }
            if (!good) {
                stable = 0;
                if (screen == "ready") { faultSince = DateTime.UtcNow; SetScreen("recovering"); }
            } else if (health.wall != lastHealth) {
                stable = signature.ToString() == lastSignature ? stable + 1 : 1;
                lastSignature = signature.ToString(); lastHealth = health.wall;
                if (stable >= 2 && screen != "ready") { SetScreen("ready"); }
            }
            if (stable >= 2 && good) { faultSince = DateTime.UtcNow; UpdateGameState(now); }
            if (screen != "ready" && (DateTime.UtcNow - faultSince).TotalSeconds > 35) FailRuntime();
        } catch (IOException) { if ((DateTime.UtcNow - faultSince).TotalSeconds > 35) FailRuntime(); }
          catch (UnauthorizedAccessException) { FailRuntime(); }
          catch (SerializationException) { if ((DateTime.UtcNow - faultSince).TotalSeconds > 35) FailRuntime(); }
          catch (ArgumentException) { FailRuntime(); }
    }
    async void FailRuntime() {
        if (closing || busy) return;
        busy = true; running = false; SetScreen("stopping");
        await Task.Run(delegate { StopOwnedHelpers(); });
        if (closing || IsDisposed) return;
        busy = false; SetScreen("runtime-error");
    }
    double nextPresenceCheck;
    bool clientPresent, gamePresent;
    int gamePid;
    int presenceScanInFlight;
    static readonly int desktopSessionId = CurrentSessionId();
    static int CurrentSessionId() {
        using (var process = Process.GetCurrentProcess()) return process.SessionId;
    }
    internal static void ScanLeagueProcesses(int sessionId, out bool clientFound, out int gamePidFound) {
        clientFound = false;
        gamePidFound = 0;
        Process[] processes = Process.GetProcesses();
        try {
            foreach (var process in processes) {
                try {
                    string name = process.ProcessName;
                    if (!clientFound && (String.Equals(name, "LeagueClientUx", StringComparison.OrdinalIgnoreCase)
                                         || String.Equals(name, "LeagueClient", StringComparison.OrdinalIgnoreCase))) {
                        if (process.SessionId == sessionId) clientFound = true;
                    } else if (gamePidFound == 0 && String.Equals(name, "League of Legends", StringComparison.OrdinalIgnoreCase)) {
                        if (process.SessionId == sessionId) gamePidFound = process.Id;
                    }
                    if (clientFound && gamePidFound != 0) break;
                } catch (InvalidOperationException) { }
                  catch (Win32Exception) { }
            }
        } finally {
            foreach (var process in processes) process.Dispose();
        }
    }
    internal static bool ConfirmClientExit(ref bool seen, ref int misses, bool client, bool game) {
        if (client || game) { seen = true; misses = 0; return false; }
        if (!seen || ++misses < 2) return false;
        seen = false;
        misses = 0;
        return true;
    }
    void ApplyProcessPresence(bool client, int pid) {
        if (closing || IsDisposed) return;
        if (pid != gamePid) matchConfirmed = false;
        if (client != clientPresent || pid != gamePid)
            nextConfigLookup = nextWindowModeCheck = DateTime.MinValue;
        clientPresent = client;
        gamePid = pid;
        gamePresent = pid != 0;
        if (!preview && !closing && !exitRequested &&
            ConfirmClientExit(ref clientSeen, ref absentSamples, clientPresent, gamePresent)) {
            if (!LeagueAutoStart.IsExitWithLeagueEnabled()) return;
            Program.Log("desktop exit: League client and game closed");
            clientExitRequested = exitRequested = true;
            Close();
        }
    }
    void RefreshProcessPresence(double now) {
        if (now < nextPresenceCheck) return;
        nextPresenceCheck = now + 2;
        if (Interlocked.CompareExchange(ref presenceScanInFlight, 1, 0) != 0) return;
        Task.Run(delegate {
            bool client = false;
            int pid = 0;
            try {
                ScanLeagueProcesses(desktopSessionId, out client, out pid);
                if (!closing && !IsDisposed && IsHandleCreated) {
                    try {
                        BeginInvoke((Action)delegate { ApplyProcessPresence(client, pid); });
                    } catch (ObjectDisposedException) { }
                      catch (InvalidOperationException) { }
                }
            } catch (Win32Exception) { }
              finally {
                Interlocked.Exchange(ref presenceScanInFlight, 0);
            }
        });
    }
    // Read the saved preference, never guess from the lobby window's dimensions.
    internal static int? ReadWindowMode(string path) {
        if (String.IsNullOrWhiteSpace(path)) return null;
        try {
            using (var file=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.ReadWrite|FileShare.Delete))
            using (var reader=new StreamReader(file)) {
                if (file.Length>1024*1024) return null;
                int? mode=null;
                string line;
                while ((line=reader.ReadLine())!=null) {
                    int eq=line.IndexOf('=');
                    if (eq<0 || !String.Equals(line.Substring(0,eq).Trim(),"WindowMode",StringComparison.OrdinalIgnoreCase)) continue;
                    string value=line.Substring(eq+1).Split(';','#')[0].Trim();
                    if (mode.HasValue || value.Length!=1 || value[0]<'0' || value[0]>'2') return null;
                    mode=value[0]-'0';
                }
                return mode;
            }
        } catch (IOException) { } catch (UnauthorizedAccessException) { }
        return null;
    }
    async void RefreshWindowMode() {
        var now=DateTime.UtcNow;
        if (checkingWindowMode || now<nextWindowModeCheck) return;
        checkingWindowMode=true;
        nextWindowModeCheck=now.AddSeconds(3);
        bool locate=now>=nextConfigLookup;
        if (locate) nextConfigLookup=now.AddSeconds(60);
        string path=gameConfig;
        int? mode=null;
        try {
            mode=await Task.Run(delegate {
                if (locate) path=LeagueAutoStart.DisplayConfig();
                return ReadWindowMode(path);
            });
            gameConfig=path;
        } catch (Exception) { gameConfig=null; }
        finally { checkingWindowMode=false; }
        if (!closing && !IsDisposed) skin.WindowModeStatus(mode);
    }
    internal static string ConnectionLabel(string state, bool fresh, bool client, bool game) {
        if (game) return fresh && (state=="in_game" || state=="death") ? "对局中" : "加载中";
        if (!client) return "英雄联盟客户端未打开";
        if (fresh && state=="champ_select") return "英雄选择中";
        // GameStart can arrive before Windows exposes a game process.
        if (fresh && (state=="loading" || state=="waiting")) return "加载中";
        return "客户端已打开，未进入对局";
    }
    static string TrayCaption(string text) {
        string full = "海克斯助手 · " + (text ?? "");
        return full.Length <= 60 ? full : full.Substring(0, 59) + "…";
    }
    internal static string RankedQueuePrefix(int? queueId) {
        if (queueId == 420) return "单双排";
        if (queueId == 440) return "灵活排位";
        return null;
    }
    internal static string RankedTestPrefix(int? queueId, string gameMode, bool? isCustomGame, int? mapId) {
        string mode = (gameMode ?? "").Trim().ToUpperInvariant();
        if (mode == "KIWI" || mode == "ARAM" || mode == "CHERRY" || mode == "ARENA"
            || mode == "TFT" || mode == "ONEFORALL" || mode == "URF"
            || mode == "ULTBOOK" || mode == "BRAWL" || mode == "STRAWBERRY")
            return null;
        if (mapId.HasValue && mapId.Value != 11) return null;
        if (queueId == 420 || queueId == 440 || queueId == 450 || queueId == 1700 || queueId == 1710) return null;
        if (queueId.HasValue && queueId.Value > 0 && queueId.Value != 3140) return null;
        if (mode == "PRACTICETOOL" || queueId == 3140) return "训练模式（排位测试）";
        if ((mode == "CLASSIC" || mode == "") && (!mapId.HasValue || mapId.Value == 11)) {
            if (isCustomGame == true && (!queueId.HasValue || queueId.Value <= 0))
                return "自定义峡谷（排位测试）";
            if (isCustomGame != false && (queueId == 0 || queueId == -1) && (mode == "CLASSIC" || mapId == 11))
                return "自定义峡谷（排位测试）";
        }
        return null;
    }
    internal static string RankedPreviewLabel(string scene) {
        switch (scene) {
            case "bp": return "选人界面";
            case "loading": return "加载界面";
            case "ingame": return "局内界面";
            default: return null;
        }
    }
    internal static string ConnectionLabel(string state, bool fresh, bool client, bool game, int? queueId, string lcuPhase) {
        return ConnectionLabel(state, fresh, client, game, queueId, lcuPhase, false, true, false, null, null, null);
    }
    internal static string ConnectionLabel(string state, bool fresh, bool client, bool game, int? queueId, string lcuPhase, bool draftAnonymous) {
        return ConnectionLabel(state, fresh, client, game, queueId, lcuPhase, draftAnonymous, true, false, null, null, null);
    }
    internal static string ConnectionLabel(string state, bool fresh, bool client, bool game, int? queueId, string lcuPhase, bool draftAnonymous, bool rankedLedgerEnabled) {
        return ConnectionLabel(state, fresh, client, game, queueId, lcuPhase, draftAnonymous, rankedLedgerEnabled, false, null, null, null);
    }
    internal static string ConnectionLabel(string state, bool fresh, bool client, bool game, int? queueId, string lcuPhase, bool draftAnonymous, bool rankedLedgerEnabled, bool customPracticeEnabled, string gameMode, bool? isCustomGame, int? mapId) {
        string ranked = RankedQueuePrefix(queueId);
        if (ranked != null && (fresh || game)) {
            if (!game && (lcuPhase == "EndOfGame" || lcuPhase == "PreEndOfGame" || lcuPhase == "WaitingForStats"))
                return ranked + " · 结算中";
            if (game && fresh && (state == "in_game" || state == "death"))
                return ranked + " · 对局中（按 Tab 看战绩，按住 ~ 或 Alt+~ 看对线）";
            if (game || (fresh && (state == "loading" || state == "waiting")))
                return ranked + " · 加载中";
            if (fresh && state == "champ_select")
                return draftAnonymous ? ranked + " · 选人中（匿名局）" : ranked + " · 选人中";
            if (client && (lcuPhase == "Matchmaking" || lcuPhase == "ReadyCheck"))
                return ranked + " · 匹配队列中";
            if (client && lcuPhase == "Lobby")
                return ranked + " · 排位房间中";
        }
        if (customPracticeEnabled && (fresh || game)) {
            string testMode = RankedTestPrefix(queueId, gameMode, isCustomGame, mapId);
            if (testMode != null) {
                if (!game && (lcuPhase == "EndOfGame" || lcuPhase == "PreEndOfGame" || lcuPhase == "WaitingForStats"))
                    return testMode + "· 结算中";
                if (game && fresh && (state == "in_game" || state == "death"))
                    return testMode + "· 对局中";
                if (game || (fresh && (state == "loading" || state == "waiting")))
                    return testMode + "· 加载中";
                if (fresh && state == "champ_select")
                    return testMode + "· 选人中";
                if (client && lcuPhase == "Lobby")
                    return testMode + "· 房间中";
            }
        }
        return ConnectionLabel(state, fresh, client, game);
    }
    internal static string ReadActivePreviewScene(string profileDir, double nowUnix) {
        try {
            string path = Path.Combine(profileDir, "ranked_preview.json");
            if (!File.Exists(path)) return null;
            var req = Program.ReadJson<RankedPreviewRequest>(path);
            if (req == null || String.IsNullOrWhiteSpace(req.scene) || req.scene == "none") return null;
            if (req.expiresAt <= nowUnix) return null;
            return req.scene == "bp" || req.scene == "loading" || req.scene == "ingame" ? req.scene : null;
        } catch (Exception) { return null; }
    }
    internal static string ExtractTopLevelSnapshotPatch(string jsonText) {
        if (String.IsNullOrEmpty(jsonText)) return null;
        int depth = 0;
        bool inStr = false, escape = false;
        int i = 0, n = jsonText.Length;
        while (i < n) {
            char ch = jsonText[i];
            if (inStr) {
                if (escape) escape = false;
                else if (ch == '\\') escape = true;
                else if (ch == '"') inStr = false;
                i++;
                continue;
            }
            if (ch == '"') {
                if (depth == 1) {
                    int start = i + 1;
                    i++;
                    bool esc = false;
                    while (i < n) {
                        char c = jsonText[i];
                        if (esc) esc = false;
                        else if (c == '\\') esc = true;
                        else if (c == '"') break;
                        i++;
                    }
                    if (i >= n) break;
                    string key = jsonText.Substring(start, i - start);
                    i++;
                    while (i < n && Char.IsWhiteSpace(jsonText[i])) i++;
                    if (i < n && jsonText[i] == ':' && key == "patch") {
                        i++;
                        while (i < n && Char.IsWhiteSpace(jsonText[i])) i++;
                        if (i < n && jsonText[i] == '"') {
                            int vStart = i + 1;
                            i++;
                            while (i < n && jsonText[i] != '"') i++;
                            if (i < n) {
                                string val = jsonText.Substring(vStart, i - vStart).Trim();
                                if (System.Text.RegularExpressions.Regex.IsMatch(val, @"^[0-9]+\.[0-9]+$"))
                                    return val;
                            }
                        }
                    }
                    continue;
                }
                inStr = true;
                i++;
                continue;
            }
            if (ch == '{') depth++;
            else if (ch == '}') { if (depth > 0) depth--; }
            i++;
        }
        return null;
    }
    static string QuickRankedSnapshotPatch() {
        try {
            string hotDir = Path.Combine(Program.Profile, "ranked-data");
            string hotC = Path.Combine(hotDir, "ranked-counters-dual.json");
            string hotR = Path.Combine(hotDir, "ranked-runes-dual.json");
            string hotI = Path.Combine(hotDir, "ranked-insights-dual.json");
            string cPath = null;
            bool ok = File.Exists(hotC) && File.Exists(hotR) && File.Exists(hotI);
            if (ok) {
                cPath = hotC;
            } else {
                if (String.IsNullOrWhiteSpace(Program.Bundle)) return null;
                string dataDir = Path.Combine(Program.Bundle, @"mvp\data");
                cPath = Path.Combine(dataDir, "ranked-counters-dual.json");
                string rPath = Path.Combine(dataDir, "ranked-runes-dual.json");
                string iPath = Path.Combine(dataDir, "ranked-insights-dual.json");
                ok = File.Exists(cPath) && File.Exists(rPath) && File.Exists(iPath);
            }
            if (!ok) return null;
            string head = "";
            using (var reader = new StreamReader(cPath, Encoding.UTF8)) {
                char[] buf = new char[4096];
                int n = reader.Read(buf, 0, buf.Length);
                head = new string(buf, 0, n);
            }
            return ExtractTopLevelSnapshotPatch(head);
        } catch (Exception) { return null; }
    }
    internal static string RankedRuntimeDetailText(string previewScene, int? queueId, string state, bool fresh, bool game, string lcuPhase, string snapshotPatch, bool snapshotStale) {
        string previewTag = RankedPreviewLabel(previewScene);
        if (previewTag != null) return "正在预览" + previewTag + "（按 Esc 关闭）";
        if (RankedQueuePrefix(queueId) == null) return null;
        bool inRankedActivity = game
            || (fresh && (state == "champ_select" || state == "loading" || state == "waiting" || state == "in_game" || state == "death"))
            || lcuPhase == "Matchmaking" || lcuPhase == "ReadyCheck"
            || lcuPhase == "EndOfGame" || lcuPhase == "PreEndOfGame" || lcuPhase == "WaitingForStats";
        if (!inRankedActivity) return null;
        if (snapshotStale) return "排位数据待更新，可前往「排位模式」刷新";
        if (!String.IsNullOrWhiteSpace(snapshotPatch)) return "排位数据 " + snapshotPatch + " 已就绪";
        return null;
    }
    internal static bool BlocksDataUpdate(string state, bool fresh, bool game) {
        return game || (fresh && (state=="champ_select" || state=="loading" || state=="waiting"
                                  || state=="in_game" || state=="death"));
    }
    System.Collections.Generic.Dictionary<string,string> heroLabels;
    string HeroLabel(string raw) {
        if(String.IsNullOrWhiteSpace(raw))return null;
        if(heroLabels==null) {
            heroLabels=new System.Collections.Generic.Dictionary<string,string>(StringComparer.OrdinalIgnoreCase);
            try {
                var file=Path.Combine(Program.Bundle,@"mvp\data\champion-names.json");
                foreach(var pair in new System.Web.Script.Serialization.JavaScriptSerializer().Deserialize<System.Collections.Generic.Dictionary<string,HeroName>>(File.ReadAllText(file,Encoding.UTF8))){
                    heroLabels[pair.Key]=pair.Value.zh;
                    heroLabels[pair.Value.id.ToString()]=pair.Value.zh;
                }
            }catch(Exception error){Program.Log("hero labels: "+error.Message);}
        }
        string zh;return heroLabels.TryGetValue(raw,out zh)?zh:raw;
    }
    sealed class HeroName { public string zh {get;set;} public int id {get;set;} }
    long lastStatesFileLength = -1;
    DateTime lastStatesFileWriteUtc = DateTime.MinValue;
    GameState lastParsedGameState;
    string lastRenderedHeadline, lastRenderedTrayCaption, lastRenderedHero, lastRenderedRankedDetail;
    bool? lastRenderedElevationHint;
    void UpdateGameState(double now) {
        RefreshProcessPresence(now);
        if (!running || screen!="ready") return;
        GameState state = lastParsedGameState;
        string statesPath = Path.Combine(Program.Output, "states.jsonl");
        try {
            var info = new FileInfo(statesPath);
            if (!info.Exists) {
                lastStatesFileLength = -1;
                lastStatesFileWriteUtc = DateTime.MinValue;
                state = lastParsedGameState = null;
            } else if (info.Length != lastStatesFileLength || info.LastWriteTimeUtc != lastStatesFileWriteUtc) {
                using (var stream = new FileStream(statesPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete)) {
                    stream.Seek(Math.Max(0, stream.Length - 16384), SeekOrigin.Begin);
                    using (var reader = new StreamReader(stream, Encoding.UTF8)) {
                        string all = reader.ReadToEnd().TrimEnd(); int last = all.LastIndexOf('\n');
                        using (var memory = new MemoryStream(Encoding.UTF8.GetBytes(last < 0 ? all : all.Substring(last + 1)))) {
                            state = (GameState)new DataContractJsonSerializer(typeof(GameState)).ReadObject(memory);
                        }
                    }
                }
                lastStatesFileLength = info.Length;
                lastStatesFileWriteUtc = info.LastWriteTimeUtc;
                lastParsedGameState = state;
            }
        } catch(IOException) { } catch(UnauthorizedAccessException) { } catch(SerializationException) { }
        // The event file is append-only across restarts. Exclude the previous run.
        bool fresh=state!=null && now>=state.wall && now-state.wall<15
            && state.wall>=(startedAt-new DateTime(1970,1,1)).TotalSeconds;
        string raw=fresh ? state.state : null;
        dataUpdateBlocked=BlocksDataUpdate(raw,fresh,gamePresent);
        bool lobby=fresh && state.lobbyConfirmed && raw=="offline";
        bool live=raw=="in_game" || raw=="death";
        bool loading=raw=="loading" || raw=="waiting";
        // A brief loss of data is not a second loading screen in the same match.
        if (!gamePresent || lobby || raw=="loading") {
            matchConfirmed=false; confirmedQueueId=null;
            confirmedGameMode=null; confirmedIsCustomGame=null; confirmedMapId=null; confirmedIsRankedTest=null;
        } else if (live) {
            matchConfirmed=true;
            if (fresh && state.queueId.HasValue) confirmedQueueId=state.queueId;
            if (fresh && !String.IsNullOrWhiteSpace(state.gameMode)) {
                string incomingMode = state.gameMode.Trim();
                bool keepPractice = String.Equals(confirmedGameMode, "PRACTICETOOL", StringComparison.OrdinalIgnoreCase)
                    && String.Equals(incomingMode, "CLASSIC", StringComparison.OrdinalIgnoreCase)
                    && (!state.mapId.HasValue || state.mapId.Value == 11);
                if (!keepPractice) confirmedGameMode = incomingMode;
            }
            if (fresh && state.isCustomGame.HasValue) confirmedIsCustomGame=state.isCustomGame;
            if (fresh && state.mapId.HasValue) confirmedMapId=state.mapId;
            if (fresh && state.isRankedTest.HasValue) confirmedIsRankedTest=state.isRankedTest;
        }
        int? qid = fresh && state.queueId.HasValue ? state.queueId : (matchConfirmed ? confirmedQueueId : null);
        string effGameMode = fresh && !String.IsNullOrWhiteSpace(state.gameMode) ? state.gameMode : (matchConfirmed ? confirmedGameMode : null);
        if (matchConfirmed && String.Equals(confirmedGameMode, "PRACTICETOOL", StringComparison.OrdinalIgnoreCase)
            && String.Equals(effGameMode, "CLASSIC", StringComparison.OrdinalIgnoreCase)
            && (!state.mapId.HasValue || state.mapId.Value == 11)) {
            effGameMode = "PRACTICETOOL";
        }
        bool? effIsCustom = fresh && state.isCustomGame.HasValue ? state.isCustomGame : (matchConfirmed ? confirmedIsCustomGame : null);
        int? effMapId = fresh && state.mapId.HasValue ? state.mapId : (matchConfirmed ? confirmedMapId : null);
        bool? effIsRankedTest = fresh && state.isRankedTest.HasValue ? state.isRankedTest : (matchConfirmed ? confirmedIsRankedTest : null);
        if (effIsRankedTest == true && !effIsCustom.HasValue && (!effMapId.HasValue || effMapId.Value == 11)
            && (!qid.HasValue || qid.Value <= 0 || qid.Value == 3140)) {
            effIsCustom = true;
        }
        string lcuPhase = fresh ? state.lcuPhase : null;
        string effState = matchConfirmed ? "in_game" : raw;
        bool effFresh = fresh || matchConfirmed;
        bool effGame = gamePresent && !lobby;
        bool draftAnonymous = fresh && state.draftAnonymous == true;
        string headline = ConnectionLabel(
            effState, effFresh, clientPresent, effGame, qid, lcuPhase, draftAnonymous, rankedLedgerEnabled,
            rankedCustomPracticeEnabled, effGameMode, effIsCustom, effMapId);
        if (headline != lastRenderedHeadline) {
            lastRenderedHeadline = headline;
            title.Text = headline;
        }
        bool showHero=!lobby && ((live && gamePresent) || (loading && (clientPresent || gamePresent))
                                || (raw=="champ_select" && clientPresent && !gamePresent));
        string heroText = showHero ? HeroLabel(state.hero) : null;
        if (heroText != lastRenderedHero) {
            lastRenderedHero = heroText;
            skin.SetHero(heroText);
        }
        if (String.IsNullOrWhiteSpace(rankedSnapshotPatch)) rankedSnapshotPatch = QuickRankedSnapshotPatch();
        string activePreview = effGame || (fresh && raw == "champ_select") ? null : ReadActivePreviewScene(Program.Profile, now);
        if (activePreview != null) {
            previewWasActive = true;
        } else if (previewWasActive) {
            previewWasActive = false;
            skin.SetRankedPreviewStatus("预览已关闭。", false, false);
        }
        string rankedDetail = RankedRuntimeDetailText(
            activePreview, qid, effState, effFresh, effGame, lcuPhase, rankedSnapshotPatch, rankedSnapshotStale);
        if (rankedDetail != lastRenderedRankedDetail) {
            lastRenderedRankedDetail = rankedDetail;
            skin.SetRankedRuntimeDetail(rankedDetail);
        }
        bool showElevationHint = !isAdmin && clientPresent && fresh
            && String.Equals(state.lcuBlockedReason, "elevated_lockfile_empty", StringComparison.Ordinal);
        if (!lastRenderedElevationHint.HasValue || lastRenderedElevationHint.Value != showElevationHint) {
            lastRenderedElevationHint = showElevationHint;
            skin.SetWeGameElevationHint(showElevationHint);
        }
        string nextTrayCaption = TrayCaption(headline);
        if (nextTrayCaption != lastRenderedTrayCaption) {
            lastRenderedTrayCaption = nextTrayCaption;
            tray.Text = nextTrayCaption;
        }
        trayMenu.SetState(headline,paused,!busy,true);
    }
    static int WaitForDataUpdate(Process process) {
        // OwnedJob returns a process found by PID. Keep its handle open before it exits
        // so .NET Framework can still obtain the exit code after WaitForExit.
        if (process.Handle==IntPtr.Zero) throw new Win32Exception();
        if (!process.WaitForExit(100000)) {
            try { process.Kill(); } catch(InvalidOperationException) { }
            throw new TimeoutException("数据检查超时");
        }
        return process.ExitCode;
    }
    async void MaybeUpdateData() {
        if(updatingData||DateTime.UtcNow<nextDataCheck)return;
        nextDataCheck=DateTime.UtcNow.AddMinutes(1);
        if(gamePresent || (running && (screen!="ready" || dataUpdateBlocked)))return;
        updatingData=true;
        bool received=false;
        try {
            var result=await Task.Run(delegate {
                using(var process=job.Start(Program.PythonCommand("data_update.py",""))) {
                    int exitCode=WaitForDataUpdate(process);
                    if(exitCode==75) return null;
                    var status=Program.ReadJson<DataUpdateStatus>(Path.Combine(Program.Profile,@"data-updates-v2\status.json"));
                    if(status==null || (exitCode!=0 && !(exitCode==1 && status.state=="kept-previous")))
                        throw new IOException("未取得本次数据检查结果");
                    return status;
                }
            });
            if(closing||IsDisposed)return;
            if(result==null) {
                nextDataCheck=DateTime.UtcNow.AddMinutes(1);
                return;
            }
            double now=(DateTime.UtcNow-new DateTime(1970,1,1)).TotalSeconds;
            nextDataCheck=DateTime.UtcNow.AddSeconds(result.state=="pending-idle"||result.state=="deferred-game"?60:Math.Max(60,Math.Min(900,result.nextCheck-now)));
            RefreshDataLabel(result);
            received=true;
            skin.RefreshBook();
            if(result.error!=null)Program.Log("data update kept previous: "+result.error);
        } catch(Exception error) {
            Program.Log("data update: "+error.Message);
            nextDataCheck=DateTime.UtcNow.AddMinutes(15);
            if(!received && !closing && !IsDisposed) RefreshDataView(null,error);
        } finally {updatingData=false;}
    }
    static string DataTime(string raw, string format = "yyyy-MM-dd HH:mm") {
        DateTimeOffset stamp;
        var invariant=System.Globalization.CultureInfo.InvariantCulture;
        return DateTimeOffset.TryParse(raw,invariant,System.Globalization.DateTimeStyles.None,out stamp)
            ? stamp.ToOffset(TimeSpan.FromHours(8)).ToString(format,invariant) : "待确认";
    }
    void RefreshDataLabel(DataUpdateStatus status) {
        RefreshDataView(status,null);
    }
    void RefreshDataView(DataUpdateStatus status,Exception checkError) {
        try {
            var meta=Program.ReadJson<DataMetaRoot>(Path.Combine(Program.Bundle,@"mvp\data\winrate.json")).meta;
            if(status==null) {
                try {status=Program.ReadJson<DataUpdateStatus>(Path.Combine(Program.Profile,@"data-updates-v2\status.json"));}
                catch(Exception){}
            }
            DateTimeOffset installed,downloaded,checkedSnapshot;
            if(status!=null && status.installed!=null && DateTimeOffset.TryParse(status.installed.snapshotAt,out downloaded) &&
               (!DateTimeOffset.TryParse(meta.snapshotAt,out installed) || downloaded>=installed)) {
                // Update checks can refer to a staged release. Only borrow its sequence for the active snapshot.
                var active=status.installed;
                if(!active.sourceSeq.HasValue && downloaded==installed && active.patch==meta.patch)
                    active.sourceSeq=meta.sourceSeq;
                if(!active.sourceSeq.HasValue && DateTimeOffset.TryParse(status.snapshotAt,out checkedSnapshot) && checkedSnapshot==downloaded)
                    active.sourceSeq=status.sourceSeq;
                meta=active;
            } else status=null; // A status belonging to an older snapshot cannot describe this one.
            string state=status==null?"":status.state;
            bool failed=checkError!=null || state=="kept-previous";
            bool pending=!failed && state=="pending-idle";
            bool deferred=!failed && state=="deferred-game";
            var coverage=status==null?null:status.statisticsCoverage;
            bool waiting=coverage!=null && coverage.status=="waiting-for-build";
            var window=status==null?null:status.regionalWindow;
            bool eventGap=window!=null && window.sampleGap;
            bool hasVersion=!String.IsNullOrWhiteSpace(meta.patch);
            string version=hasVersion?"国服 "+meta.patch:null;
            string batch=meta.sourceSeq>0?"第 "+meta.sourceSeq+" 期":"";
            // The active data can remain usable even if a later update check fails.
            string caption=hasVersion?"已载入":"待确认";
            string result=state=="current"?"未发现新版":state=="updated"?"已更新":
                pending?"已下载":deferred?"已暂缓":"尚未检查";
            var warnings=new List<string>();
            if(failed) {
                string error=(checkError==null && status!=null ? status.error : null)??"";
                bool timeout=checkError is TimeoutException || error.IndexOf("timed out",StringComparison.OrdinalIgnoreCase)>=0;
                result=timeout?"检查超时":"检查失败";
                string reason=timeout?"未在规定时间内收到结果。":
                    error.Contains("latest.json") && error.Contains("No such file")?"未找到更新目录中的数据清单。":
                    error.Contains("older")?"更新源的数据早于当前数据。":
                    error.Contains("hash mismatch")?"新版数据未通过完整性检查。":"未能确认是否有新版。";
                warnings.Add(reason+(hasVersion?"当前数据仍可使用。":""));
            }
            if(pending) {
                string incoming=status.sourceSeq>0 && status.sourceSeq!=meta.sourceSeq?"第 "+status.sourceSeq+" 期":"新版数据";
                warnings.Add(incoming+"已下载，空闲时自动启用。");
            }
            if(deferred) warnings.Add("对局中暂停检查，空闲后自动继续。");
            if(waiting) warnings.Add("当前统计尚未收录本机游戏版本的对局。");
            if(eventGap) warnings.Add(window.active?"统计范围与当前活动时段不一致。":"样本尚未完全覆盖活动后的对局。");
            string schedule=failed?"每 15 分钟重试":pending?"空闲时启用":deferred?"空闲后检查":
                waiting||eventGap?"每 15 分钟":status==null?"空闲时检查":"每小时";
            string checkedTime=status==null||String.IsNullOrWhiteSpace(status.checkedAt)?"暂无记录":DataTime(status.checkedAt);
            if(checkError!=null)checkedTime=DataTime(DateTimeOffset.UtcNow.ToString("o"));
            string snapshot=DataTime(meta.snapshotAt);
            skin.DataStatus(version,caption,"数据截止 "+snapshot+"（北京时间）", DataTime(meta.snapshotAt, "yyMMdd"));
            skin.DataOverview(batch,snapshot,checkedTime,result,schedule,String.Join(" ",warnings));

            if(meta.window!=null)
                skin.DataDetail("样本区间",DataTime(meta.window.start)+" 至 "+DataTime(meta.window.end_exclusive)+"（不含截止时刻）");
            skin.DataDetail("持有胜率","统计该英雄在结算时持有这枚符文的对局。高胜率组合按单枚符文排序，整套玩法没有单独统计胜率。");
            skin.DataDetail("选卡提示","卡名确认后，标出命中的套路核心。至少两张有可比数据时，还会标出显示胜率唯一最高的卡。并列时只提示核心。");
            if(meta.balanceScope=="version-cumulative-mixed-builds")
                skin.DataDetail("统计范围","合并了同一版本多次更新后的对局。");
            var rules=status==null?null:status.headlinerRules;
            skin.DataDetail("本机版本",rules!=null?rules.gameBuild:coverage!=null?coverage.gameBuild:null);
            if(rules!=null)
                skin.DataDetail("赛季之星",rules.status=="reviewed"?rules.headlinerCount+" 种规则已核对":"规则待核对");
            skin.DataDetail("样本版本",coverage==null||coverage.sampleBuilds==null||coverage.sampleBuilds.Length==0?
                "待确认":String.Join("、",coverage.sampleBuilds));
            if(window!=null) {
                string sample=window.sampleScope=="before"?"活动前样本":window.sampleScope=="mixed"?"跨活动时段的样本":
                    window.sampleScope=="during"?"活动时间内样本":window.sampleScope=="after"?"活动结束后样本":"活动覆盖待核";
                skin.DataDetail("国服活动",window.title+" · "+sample+"\n"+DataTime(window.start)+" 至 "+DataTime(window.endExclusive)+"（不含截止时刻）");
            }
        } catch(Exception error) {
            skin.DataStatus(null,"读取失败","无法读取胜率数据，请检查数据文件。");
            skin.DataOverview("","—","—","—","—","无法读取胜率数据，请检查数据文件。");
            Program.Log("data label: "+error.Message);
        }
    }
    void StopOwnedHelpers() {
        lock (helperGate) {
        try {
            if (supervisor != null && !supervisor.HasExited) {
                File.WriteAllText(Path.Combine(Program.Output, "STOP"), ""); supervisor.WaitForExit(5000);
            }
        } catch (Exception error) { Program.Log("stop: " + error.Message); }
        finally {
            // Covers a supervisor crash leaving descendants alive, too.
            job.Terminate();
            perfJob.Terminate();
            if (perfWorker != null) { perfWorker.Dispose(); perfWorker = null; }
            if (supervisor != null) { supervisor.Dispose(); supervisor = null; }
        }
        }
    }
    async void RequestElevatedRestart() {
        if (preview || closing || isAdmin || elevatingRestart) return;
        if (IsMatchActiveForUpdate()) {
            skin.SetWeGameElevationFeedback("检测到正在选人或对局中，为避免中断浮层，请本局结束后再切换管理员权限。", false);
            return;
        }
        elevatingRestart = true;
        skin.SetElevatedRestartBusy(true);
        try {
            var info = new ProcessStartInfo(Assembly.GetExecutingAssembly().Location, Program.TakeoverElevatedArgument) {
                UseShellExecute = true,
                Verb = "runas",
            };
            Process.Start(info);
            Program.Log("desktop elevated restart requested by user");
            skin.SetWeGameElevationFeedback("正在以管理员权限重启，请稍候…", false);
            await Task.Delay(15000);
            if (!closing && !IsDisposed && elevatingRestart) {
                elevatingRestart = false;
                skin.SetElevatedRestartBusy(false);
                skin.SetWeGameElevationFeedback("管理员接管超时，当前实例继续运行，可稍后重试。", true);
            }
        } catch (Win32Exception ex) {
            elevatingRestart = false;
            skin.SetElevatedRestartBusy(false);
            if (ex.NativeErrorCode == 1223) {
                Program.Log("desktop elevated restart cancelled by user");
                skin.SetWeGameElevationFeedback("已取消管理员重启，助手继续以当前权限运行。", false);
            } else {
                Program.Log("desktop elevated restart failed: " + ex.Message);
                skin.SetWeGameElevationFeedback("未能启动管理员实例，请手动右键程序选择「以管理员身份运行」。", true);
            }
        } catch (Exception ex) {
            elevatingRestart = false;
            skin.SetElevatedRestartBusy(false);
            Program.Log("desktop elevated restart error: " + ex.Message);
            skin.SetWeGameElevationFeedback("未能启动管理员实例，请手动右键程序选择「以管理员身份运行」。", true);
        }
    }
    void HideToTray() {
        if (closing || preview) return;
        Hide(); ShowInTaskbar = false;
        SyncPulseInterval();
        string cap = TrayCaption(title.Text);
        if (cap != lastRenderedTrayCaption) { lastRenderedTrayCaption = cap; tray.Text = cap; }
    }
    internal void RestoreWindow() {
        if (closing) return;
        ShowInTaskbar = true; Show(); WindowState = FormWindowState.Normal;
        SyncPulseInterval();
        RefreshFrame();
        Native.ShowWindow(Handle, 9); Native.SetForegroundWindow(Handle); Activate();
    }
    async Task TogglePause() {
        if (busy || closing || (!running && !paused)) return;
        if (paused) { await CheckAndStart(false); return; }
        busy = true;  running = false;
        SetScreen("stopping");
        await Task.Run(delegate { StopOwnedHelpers(); });
        if (closing || IsDisposed) return;
        busy = false; paused = true; SetScreen("paused");
    }
    void ShowChoiceSettings(ShortcutSettings settings, bool error=false) {
        loadingChoiceSettings=true;
        try {
            rankedLedgerEnabled = settings != null ? settings.rankedLedger : true;
            rankedCustomPracticeEnabled = settings != null && settings.rankedCustomPractice;
            skin.ChoiceLightStatus(settings,error);
        }
        finally { loadingChoiceSettings=false; }
    }
    void SaveChoiceSettings(object sender, System.Windows.RoutedEventArgs args) {
        if(loadingChoiceSettings) return;
        SavePreference(delegate(ShortcutSettings updated) {
            if(sender==skin.DraftRankFrame) updated.draftRankFrame=skin.DraftRankFrame.IsChecked==true;
            else if(sender==skin.DraftRankFrameWidth) updated.draftRankFrameWidth=(int)Math.Round(skin.DraftRankFrameWidth.Value);
            else if(sender==skin.PortraitOnCards) updated.portraitOnCards=skin.PortraitOnCards.IsChecked==true;
            else if(sender==skin.HoverBlueEdge) updated.hoverBlueEdge=skin.HoverBlueEdge.IsChecked==true;
            else if(sender==skin.RecommendationSound) updated.recommendationSound=skin.RecommendationSound.IsChecked==true;
        });
    }
    void SavePreference(Action<ShortcutSettings> change) {
        if(loadingChoiceSettings) return;
        string path=Path.Combine(Program.Profile,"settings.json");
        try {
            var updated=ShortcutSettings.Load(path);
            change(updated);
            updated.Save(path);
            ShowChoiceSettings(updated);
        } catch(Exception error) {
            Program.Log("choice settings: "+error.Message);
            ShowChoiceSettings(ReadShortcutSettings(),true);
        }
    }
    static ShortcutSettings ReadShortcutSettings() {
        try {
            return ShortcutSettings.Load(Path.Combine(Program.Profile, "settings.json"));
        } catch (Exception err) { Program.Log("settings read: " + err.Message); return new ShortcutSettings(); }
    }
    internal static void WriteRankedPreviewFile(string profileDir, string scene, int ttlSeconds = 60) {
        string path = Path.Combine(profileDir, "ranked_preview.json");
        if (String.IsNullOrWhiteSpace(scene) || scene == "none") {
            if (File.Exists(path)) File.Delete(path);
            return;
        }
        Directory.CreateDirectory(profileDir);
        double now = (DateTime.UtcNow - new DateTime(1970, 1, 1)).TotalSeconds;
        int ttl = Math.Max(5, Math.Min(ttlSeconds, 300));
        var payload = new RankedPreviewRequest {
            scene = scene,
            createdAt = now,
            expiresAt = now + ttl,
            ttlSeconds = ttl,
            token = Guid.NewGuid().ToString("N").Substring(0, 12)
        };
        string temp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try {
            using (var file = new FileStream(temp, FileMode.CreateNew, FileAccess.Write))
                new DataContractJsonSerializer(typeof(RankedPreviewRequest)).WriteObject(file, payload);
            if (File.Exists(path)) File.Replace(temp, path, null); else File.Move(temp, path);
        } finally { if (File.Exists(temp)) File.Delete(temp); }
    }
    void TriggerRankedPreview(string scene, string label) {
        if (preview || closing) return;
        try {
            if (scene == "none") {
                previewWasActive = false;
                WriteRankedPreviewFile(Program.Profile, "none");
                skin.SetRankedPreviewStatus("已关闭预览。", false, false);
                return;
            }
            if (paused) {
                skin.SetRankedPreviewStatus("助手当前已暂停，请先在「运行总览」继续运行。", false, true);
                return;
            }
            if (!running || screen != "ready") {
                skin.SetRankedPreviewStatus("助手正在准备中，请稍候再试。", false, true);
                return;
            }
            if (gamePresent || dataUpdateBlocked) {
                previewWasActive = false;
                WriteRankedPreviewFile(Program.Profile, "none");
                skin.SetRankedPreviewStatus("正在对局中，暂不可开启预览。", false, true);
                return;
            }
            WriteRankedPreviewFile(Program.Profile, scene, 60);
            previewWasActive = true;
            skin.SetRankedPreviewStatus("正在预览" + label + "，按 Esc 或点「关闭预览」退出。", true, false);
        } catch (Exception error) {
            Program.Log("ranked preview: " + error.Message);
            skin.SetRankedPreviewStatus("暂时无法开启预览，请稍后重试。", false, true);
        }
    }
    async Task RefreshRankedDataStatus(bool keepLedgerNote = false) {
        if (preview || closing || rankedStatusBusy) return;
        rankedStatusBusy = true;
        skin.RankedClearLedger.IsEnabled = false;
        string report = Path.Combine(Program.Output, "ranked-status-" + Guid.NewGuid().ToString("N") + ".json");
        try {
            Directory.CreateDirectory(Program.Output);
            var status = await Task.Run(delegate {
                using (var process = job.Start(Program.PythonCommand("desktop_backend.py", "--ranked-status --report " + Program.Quote(report)))) {
                    if (!process.WaitForExit(15000)) { process.Kill(); throw new TimeoutException("状态检测超时"); }
                    return Program.ReadJson<RankedDataStatus>(report);
                }
            });
            if (!closing && !IsDisposed) {
                rankedSnapshotStale = status != null && status.ready && status.stale;
                skin.ShowRankedDataStatus(status, status != null && !status.ready ? status.error : null, keepLedgerNote);
                if (status != null && status.ready) {
                    ApplyRankedSyncStatus(status.sync, status.snapshotPatch);
                    if (status.counter != null && status.counter.exists) {
                        string patch = !String.IsNullOrWhiteSpace(status.snapshotPatch) ? status.snapshotPatch
                            : (!String.IsNullOrWhiteSpace(status.counter.patch) ? status.counter.patch : null);
                        if (!String.IsNullOrWhiteSpace(patch)) rankedSnapshotPatch = patch;
                    }
                }
            }
        } catch (Exception error) {
            Program.Log("ranked status: " + error.Message);
            if (!closing && !IsDisposed) skin.ShowRankedDataStatus(null, error.Message, keepLedgerNote);
        } finally {
            try { File.Delete(report); } catch (Exception) { }
            rankedStatusBusy = false;
            if (!closing && !IsDisposed) {
                skin.RankedClearLedger.IsEnabled = true;
            }
        }
    }
    async Task ClearRankedLedger() {
        if (preview || closing || rankedStatusBusy) return;
        rankedStatusBusy = true;
        skin.RankedClearLedger.IsEnabled = false;
        skin.SetRankedLedgerFeedback("正在清空对线记录…", false);
        string report = Path.Combine(Program.Output, "ranked-clear-" + Guid.NewGuid().ToString("N") + ".json");
        try {
            Directory.CreateDirectory(Program.Output);
            var result = await Task.Run(delegate {
                using (var process = job.Start(Program.PythonCommand("desktop_backend.py", "--clear-ranked-ledger --report " + Program.Quote(report)))) {
                    if (!process.WaitForExit(15000)) { process.Kill(); throw new TimeoutException("清空超时"); }
                    return Program.ReadJson<RankedClearLedgerResult>(report);
                }
            });
            if (!closing && !IsDisposed) {
                if (result != null && result.ready) {
                    string msg = result.cleared > 0 ? "已清空对线记录。" : "当前暂无可清空的对线记录。";
                    skin.SetRankedLedgerFeedback(msg, false);
                } else {
                    skin.SetRankedLedgerFeedback("清空失败，请稍后重试。", true);
                }
            }
        } catch (Exception error) {
            Program.Log("ranked ledger clear: " + error.Message);
            if (!closing && !IsDisposed) skin.SetRankedLedgerFeedback("清空失败，请稍后重试。", true);
        } finally {
            try { File.Delete(report); } catch (Exception) { }
            rankedStatusBusy = false;
            if (!closing && !IsDisposed) {
                skin.RankedClearLedger.IsEnabled = true;
            }
        }
        await RefreshRankedDataStatus(true);
        if (!closing && !IsDisposed && skin.CurrentPage == "ranked-ledger") {
            await RefreshRankedLedgerDashboard();
        }
    }
    async void ScheduleAutoCacheCleanup() {
        if (preview || closing || autoCacheCleanScheduled) return;
        autoCacheCleanScheduled = true;
        try {
            await Task.Delay(30000);
            if (preview || closing || IsDisposed) return;
            var res = await Task.Run(() => CacheCleaner.CleanDefault());
            int removedInstallers = await Task.Run(() => AssistantUpdate.CleanupOldUpdates(skin.VersionLabel));
            Program.Log(String.Format(
                System.Globalization.CultureInfo.InvariantCulture,
                "cache cleaner auto: removed={0} freed={1:0.1}MB skipped={2} oldUpdates={3}",
                res.RemovedDirs, res.FreedBytes / (1024.0 * 1024.0), res.SkippedDirs, removedInstallers));
            if (!closing && !IsDisposed && skin.CurrentPage == "autolaunch") {
                await RefreshCacheCleanerSummaryAsync();
            }
        } catch (Exception ex) {
            Program.Log("cache cleaner auto: error " + ex.Message);
        }
    }
    async Task RefreshCacheCleanerSummaryAsync(string overrideFeedback = null, bool highlightFeedback = false, bool errorFeedback = false) {
        if (preview || closing || cacheCleanerBusy) return;
        try {
            var info = await Task.Run(() => CacheCleaner.InspectDefault());
            if (closing || IsDisposed) return;
            string summary = info.CandidateDirs > 0
                ? ("可释放 " + CacheCleaner.FormatMegabytes(info.ReclaimableBytes) + "（" + info.CandidateDirs + " 个旧版缓存目录）")
                : "当前无需清理，旧版缓存已精简";
            string feedback = overrideFeedback ?? "保留当前与最近 1 个回滚版本，启动 30 秒后自动清理更早缓存，不影响设置与记录。";
            skin.SetCacheCleanerState(summary, feedback, false, info.CandidateDirs > 0, highlightFeedback, errorFeedback);
        } catch (Exception ex) {
            Program.Log("cache cleaner inspect: " + ex.Message);
            if (!closing && !IsDisposed) {
                skin.SetCacheCleanerState("暂时无法检查旧版缓存", "稍后可再次点击清理按钮重试。", false, false, false, true);
            }
        }
    }
    async Task CleanOldCacheAsync() {
        if (preview || closing || cacheCleanerBusy) return;
        cacheCleanerBusy = true;
        skin.SetCacheCleanerState("正在清理旧版缓存…", "正在安全移除更早版本的缓存目录，保留当前与最近 1 个回滚版本…", true, false, false, false);
        string feedback;
        bool highlight = false;
        bool isError = false;
        try {
            var res = await Task.Run(() => CacheCleaner.CleanDefault());
            Program.Log(String.Format(
                System.Globalization.CultureInfo.InvariantCulture,
                "cache cleaner manual: removed={0} freed={1:0.1}MB skipped={2}",
                res.RemovedDirs, res.FreedBytes / (1024.0 * 1024.0), res.SkippedDirs));
            if (res.RemovedDirs > 0) {
                feedback = "已清理 " + res.RemovedDirs + " 个旧版目录，释放 " + CacheCleaner.FormatMegabytes(res.FreedBytes)
                    + (res.SkippedDirs > 0 ? ("（跳过 " + res.SkippedDirs + " 个占用中目录）") : "。");
                highlight = true;
            } else if (res.SkippedDirs > 0) {
                feedback = "有 " + res.SkippedDirs + " 个旧版目录正在被占用，已自动跳过。";
            } else {
                feedback = "没有可清理的更早版本缓存，已保留当前与最近 1 个回滚版本。";
            }
        } catch (Exception ex) {
            Program.Log("cache cleaner manual: error " + ex.Message);
            feedback = "清理未完成，请稍后重试。";
            isError = true;
        } finally {
            cacheCleanerBusy = false;
        }
        await RefreshCacheCleanerSummaryAsync(feedback, highlight, isError);
    }
    async Task RefreshRankedLedgerDashboard(bool syncRecent = false) {
        if (preview || closing || rankedLedgerBusy) return;
        rankedLedgerBusy = true;
        skin.RankedLedgerRefresh.IsEnabled = false;
        if (syncRecent) skin.RankedLedgerRefresh.Content = "同步中…";
        string report = Path.Combine(Program.Output, "ranked-ledger-" + Guid.NewGuid().ToString("N") + ".json");
        string args = (syncRecent ? "--ranked-ledger-dashboard --sync --report " : "--ranked-ledger-dashboard --report ")
            + Program.Quote(report);
        int timeoutMs = syncRecent ? 60000 : 15000;
        bool timedOut = false;
        string timeoutError = null;
        try {
            Directory.CreateDirectory(Program.Output);
            var dash = await Task.Run(delegate {
                using (var process = job.Start(Program.PythonCommand("desktop_backend.py", args))) {
                    if (!process.WaitForExit(timeoutMs)) { process.Kill(); throw new TimeoutException("对线账本同步超时，已展示本地记录"); }
                    return Program.ReadJson<RankedLedgerDashboard>(report);
                }
            });
            if (syncRecent && dash != null && dash.syncResult != null) {
                var sr = dash.syncResult;
                Program.Log("ranked ledger sync: synced=" + sr.synced
                    + " reason=" + (sr.reason ?? "")
                    + " updated=" + sr.updated
                    + " deleted=" + sr.deleted
                    + (String.IsNullOrWhiteSpace(sr.errorCode) ? "" : (" errorCode=" + sr.errorCode)));
            }
            if (!closing && !IsDisposed) {
                skin.ShowRankedLedgerDashboard(dash, dash != null && !dash.ready ? dash.error : null);
            }
        } catch (TimeoutException error) {
            Program.Log("ranked ledger dashboard timeout: " + error.Message);
            timedOut = true;
            timeoutError = error.Message;
        } catch (Exception error) {
            Program.Log("ranked ledger dashboard: " + error.Message);
            if (!closing && !IsDisposed) skin.ShowRankedLedgerDashboard(null, error.Message);
        } finally {
            try { File.Delete(report); } catch (Exception) { }
        }
        if (timedOut) {
            RankedLedgerDashboard fallback = null;
            if (syncRecent && !closing && !IsDisposed) {
                string localReport = Path.Combine(Program.Output, "ranked-ledger-local-" + Guid.NewGuid().ToString("N") + ".json");
                try {
                    fallback = await Task.Run(delegate {
                        using (var p = job.Start(Program.PythonCommand("desktop_backend.py", "--ranked-ledger-dashboard --report " + Program.Quote(localReport)))) {
                            if (p.WaitForExit(10000) && File.Exists(localReport))
                                return Program.ReadJson<RankedLedgerDashboard>(localReport);
                            return null;
                        }
                    });
                } catch (Exception) { }
                finally { try { File.Delete(localReport); } catch (Exception) { } }
            }
            if (!closing && !IsDisposed) {
                if (fallback != null && fallback.ready) {
                    fallback.syncResult = new RankedLedgerSyncResult { synced = false, reason = "partial_timeout", errorCode = "desktop_timeout" };
                    skin.ShowRankedLedgerDashboard(fallback, null);
                } else {
                    skin.ShowRankedLedgerDashboard(null, timeoutError);
                }
            }
        }
        rankedLedgerBusy = false;
        if (!closing && !IsDisposed) {
            skin.RankedLedgerRefresh.Content = "刷新";
            skin.RankedLedgerRefresh.IsEnabled = true;
        }
    }
    internal static string FormatRankedSyncSummary(RankedSyncStatus sync, string fallbackPatch) {
        if (sync == null || String.IsNullOrWhiteSpace(sync.state) || sync.state == "idle") {
            return String.IsNullOrWhiteSpace(fallbackPatch)
                ? "空闲时自动保持最新"
                : "已是最新排位数据";
        }
        if (sync.state == "checking") {
            return "正在检查排位数据更新…";
        }
        if (sync.state == "running") {
            if (sync.total > 0) {
                int pct = Math.Max(0, Math.Min(100, (int)Math.Round(sync.completed * 100.0 / sync.total)));
                return "正在更新排位数据（" + pct + "%）…";
            }
            return "正在更新排位数据…";
        }
        if (sync.state == "paused") {
            return sync.reason == "in_match" ? "更新已暂停，空闲时继续" : "已暂停更新";
        }
        if (sync.state == "updated") {
            return !String.IsNullOrWhiteSpace(sync.updatedAt)
                ? ("已更新至最新排位数据 · " + DataTime(sync.updatedAt, "MM-dd HH:mm"))
                : "已更新至最新排位数据";
        }
        if (sync.state == "up_to_date") {
            if (sync.reason == "remote_unreachable") return "暂时连不上服务器，继续使用当前数据";
            if (sync.reason == "waiting_remote_patch") return "新版排位数据整理中，稍后自动更新";
            return "已是最新排位数据";
        }
        if (sync.state == "skipped_degraded") {
            return "暂时无法连接数据源，继续使用现有数据";
        }
        if (sync.state == "error") {
            return "暂时连不上服务器，继续使用当前数据";
        }
        return "已是最新排位数据";
    }
    void ApplyRankedSyncStatus(RankedSyncStatus sync, string fallbackPatch) {
        string state = sync == null ? "" : (sync.state ?? "");
        bool active = state == "running" || state == "checking";
        bool err = state == "error";
        bool warn = state == "paused" || state == "skipped_degraded";
        rankedSyncActive = active || rankedSyncManualBusy;
        skin.SetRankedSyncState(FormatRankedSyncSummary(sync, fallbackPatch), rankedSyncActive, err, warn);
    }
    internal static void WriteRankedSyncCommand(string profileDir, string action, bool force = true) {
        string dir = Path.Combine(profileDir, "ranked-data");
        Directory.CreateDirectory(dir);
        string flagPath = Path.Combine(dir, "sync-pause.flag");
        if (action == "pause") {
            File.WriteAllText(flagPath, "pause", new UTF8Encoding(false));
        } else if (File.Exists(flagPath)) {
            File.Delete(flagPath);
        }
        string cmdPath = Path.Combine(dir, "sync-command.json");
        var payload = new RankedSyncCommand {
            action = action,
            force = force,
            requestedAt = (DateTime.UtcNow - new DateTime(1970, 1, 1)).TotalSeconds
        };
        string temp = cmdPath + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try {
            using (var file = new FileStream(temp, FileMode.CreateNew, FileAccess.Write))
                new DataContractJsonSerializer(typeof(RankedSyncCommand)).WriteObject(file, payload);
            if (File.Exists(cmdPath)) File.Replace(temp, cmdPath, null); else File.Move(temp, cmdPath);
        } finally { if (File.Exists(temp)) File.Delete(temp); }
    }
    async void PollRankedSyncStatus() {
        if (DateTime.UtcNow < nextRankedSyncPoll) return;
        nextRankedSyncPoll = DateTime.UtcNow.AddMilliseconds(900);
        try {
            string path = Path.Combine(Program.Profile, @"ranked-data\sync-status.json");
            if (!File.Exists(path)) return;
            var sync = Program.ReadJson<RankedSyncStatus>(path);
            if (sync == null) return;
            string prev = rankedSyncLastState;
            rankedSyncLastState = sync.state;
            ApplyRankedSyncStatus(sync, null);
            if ((prev == "running" || prev == "checking") && (sync.state == "updated" || sync.state == "up_to_date" || sync.state == "skipped_degraded")) {
                rankedSnapshotPatch = QuickRankedSnapshotPatch();
                await RefreshRankedDataStatus();
            }
        } catch (IOException) { } catch (UnauthorizedAccessException) { } catch (SerializationException) { }
    }
    async Task ToggleRankedSync() {
        if (preview || closing) return;
        try {
            if (rankedSyncActive) {
                WriteRankedSyncCommand(Program.Profile, "pause", false);
                rankedSyncActive = false;
                skin.SetRankedSyncState("正在暂停更新…", false, false, true);
                return;
            }
            if (gamePresent || dataUpdateBlocked) {
                skin.SetRankedSyncState("正在对局中，请在对局结束后再检查更新。", false, false, true);
                return;
            }
            if (running && screen == "ready") {
                WriteRankedSyncCommand(Program.Profile, "start", true);
                rankedSyncActive = true;
                rankedSyncLastState = "checking";
                nextRankedSyncPoll = DateTime.MinValue;
                skin.SetRankedSyncState("正在检查排位数据更新…", true, false, false);
                return;
            }
            if (rankedSyncManualBusy) return;
            rankedSyncManualBusy = true;
            rankedSyncActive = true;
            rankedSyncLastState = "checking";
            nextRankedSyncPoll = DateTime.MinValue;
            WriteRankedSyncCommand(Program.Profile, "start", true);
            skin.SetRankedSyncState("正在更新排位数据…", true, false, false);
            string report = Path.Combine(Program.Output, "ranked-sync-" + Guid.NewGuid().ToString("N") + ".json");
            try {
                Directory.CreateDirectory(Program.Output);
                await Task.Run(delegate {
                    using (var process = job.Start(Program.PythonCommand("desktop_backend.py", "--sync-ranked-data --report " + Program.Quote(report)))) {
                        process.WaitForExit();
                    }
                });
            } finally {
                try { File.Delete(report); } catch (Exception) { }
                rankedSyncManualBusy = false;
                rankedSyncActive = false;
            }
            if (!closing && !IsDisposed) {
                rankedSnapshotPatch = QuickRankedSnapshotPatch();
                await RefreshRankedDataStatus();
            }
        } catch (Exception error) {
            Program.Log("ranked sync: " + error.Message);
            rankedSyncActive = false;
            if (!closing && !IsDisposed) skin.SetRankedSyncState("检查更新失败，请稍后重试。", false, true, false);
        }
    }
    void SetUpCardLayouts() {
        try {
            var index=Program.ReadJson<CardLayoutIndex>(Path.Combine(Program.Bundle,@"mvp\data\card-presets.json"));
            string cardLayoutKey=index.defaultId;
            string saved=Path.Combine(Program.Profile,"card-layout-v2.txt");
            bool legacy=!File.Exists(saved);
            if(legacy)saved=Path.Combine(Program.Profile,"card-layout.txt");
            if(File.Exists(saved) && new FileInfo(saved).Length<=80) {
                string value=File.ReadAllText(saved).Trim();
                if(!(legacy && value=="original") && Array.Exists(index.layouts,item=>item.id==value))cardLayoutKey=value;
            }
            skin.CardLayouts.Configure(index,cardLayoutKey);
            skin.NavCardLayouts.Click+=delegate {
                skin.CardLayouts.Open();
            };
            skin.CardLayouts.Save.Click+=delegate { SaveCardLayout(); };
        } catch(Exception error) {
            Program.Log("card layouts: "+error.Message);
            skin.NavCardLayouts.IsEnabled=false;
            skin.NavCardLayoutsTab.IsEnabled=false;
        }
    }
    void SaveCardLayout() {
        var key=skin.CardLayouts.SelectedKey;
        if(key==null)return;
        string path=Path.Combine(Program.Profile,"card-layout-v2.txt"), temporary=path+"."+Guid.NewGuid().ToString("N")+".tmp";
        try {
            File.WriteAllText(temporary,key,new UTF8Encoding(false));
            if(File.Exists(path))File.Replace(temporary,path,null); else File.Move(temporary,path);
            skin.CardLayouts.MarkSaved(key);
            skin.RefreshLayoutExample();
        } catch(Exception error) {
            Program.Log("card layout settings: "+error.Message);
            skin.CardLayouts.Message("保存失败，请重试。",true);
        } finally {
            try { File.Delete(temporary); } catch(IOException) {}
        }
    }
    async void OnClosing(object sender, FormClosingEventArgs e) {
        if (allowClose || preview) return;
        if (!exitRequested && e.CloseReason == CloseReason.UserClosing) { e.Cancel = true; HideToTray(); return; }
        e.Cancel = true;
        if (closing) return;
        closing = true; running = false; pulse.Stop(); SetScreen("stopping");
        try { WriteRankedPreviewFile(Program.Profile, "none"); } catch (Exception) { }
        StartupNotification.HideRelease();
        if (clientExitRequested) {
            Hide();
            StartupNotification.Notify(this, true, leagueAutoLaunch);
        }
        await Task.WhenAll(Task.Run(delegate { StopOwnedHelpers(); }),
            Task.Delay(clientExitRequested ? StartupNotification.DisplayMs : 0));
        allowClose = true; tray.Visible = false; Close();
    }
    void UpdatePerfSubscription() {
        if(preview || closing || IsDisposed || Disposing) return;
        if((Visible && skin.CurrentPage=="performance") || skin.PerfContinue.IsChecked==true) {
            perfTimer.Start();
            RefreshPerformance();
        } else {
            perfTimer.Stop();
            if(perfWorker!=null) {
                perfJob.Terminate();
                perfWorker.Dispose();
                perfWorker=null;
            }
            displayedPerfWall=-1;
            nextPerfStart=DateTime.MinValue;
        }
    }
    void RefreshPerformance() {
        if(preview || closing || IsDisposed || Disposing) return;
        bool show=Visible && skin.CurrentPage=="performance";
        if(perfWorker!=null && perfWorker.HasExited) { perfWorker.Dispose(); perfWorker=null; }
        if(!show && perfWorker!=null) return;
        var path=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            @"HextechAssistantJD\performance\latest.json");
        PerformanceReport report=null;
        try { report=Program.ReadJson<PerformanceReport>(path); }
        catch(IOException) { }
        catch(SerializationException) { }
        catch(UnauthorizedAccessException) { }
        double now=(DateTime.UtcNow-new DateTime(1970,1,1)).TotalSeconds;
        if(report!=null && report.running && report.wall<=now+2 && now-report.wall<=Math.Max(15,report.intervalSeconds*2+2)
            && report.monitorPid>0 && Program.Alive(report.monitorPid)) {
            if(show && report.wall!=displayedPerfWall) {
                skin.ShowPerformance(report,null);
                displayedPerfWall=report.wall;
            }
            return;
        }
        string message="正在等待读数。首次采样显示内存，下一次采样显示 CPU。";
        if(perfWorker==null && DateTime.UtcNow>=nextPerfStart) {
            nextPerfStart=DateTime.UtcNow.AddSeconds(15);
            try {
                var cmd=Program.PythonCommand("assistant_monitor.py","player --assistant-exe "+Program.Quote(Assembly.GetExecutingAssembly().Location));
                perfWorker=perfJob.Start(cmd);
            } catch(Exception e) {
                message="采集器启动失败，正在重试。";
                Program.Log("performance monitor: "+e.Message);
            }
        }
        if(show) { displayedPerfWall=-1; skin.ShowPerformance(null,message); }
    }
    protected override void Dispose(bool disposing) {
        if (disposing) {
            perfTimer.Dispose(); perfJob.Dispose(); if(perfWorker!=null) perfWorker.Dispose();
            job.Dispose(); pulse.Dispose(); tray.Visible = false;
            if (tray.ContextMenuStrip != null) tray.ContextMenuStrip.Dispose();
            trayMenu.Dispose(); tray.Dispose(); tips.Dispose();
        }
        base.Dispose(disposing);
    }
}

internal sealed class OwnedJob : IDisposable {
    IntPtr handle;
    readonly object gate = new object(); bool disposed;
    void Ensure() {
        if (disposed) throw new ObjectDisposedException("OwnedJob");
        if (handle != IntPtr.Zero) return;
        handle = Native.CreateJobObject(IntPtr.Zero, null);
        if (handle == IntPtr.Zero) throw new Win32Exception();
        var limits = new Native.JobLimits(); limits.BasicLimitInformation.LimitFlags = 0x2000;
        if (!Native.SetInformationJobObject(handle, 9, ref limits, (uint)Marshal.SizeOf(limits))) throw new Win32Exception();
    }
    internal Process Start(ProcessStartInfo start) {
        lock (gate) {
            Ensure(); var startup = new Native.Startup(); startup.cb = Marshal.SizeOf(startup);
            var values = new SortedDictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            foreach (string key in start.EnvironmentVariables.Keys) values[key] = start.EnvironmentVariables[key];
            var environment = new StringBuilder();
            foreach (var item in values) environment.Append(item.Key).Append('=').Append(item.Value).Append('\0');
            environment.Append('\0');
            IntPtr block = Marshal.StringToHGlobalUni(environment.ToString()); Native.ProcessInfo process;
            try {
                // Assign suspended, before Python can spawn descendants.
                if (!Native.CreateProcess(start.FileName, new StringBuilder(Program.Quote(start.FileName) + " " + start.Arguments), IntPtr.Zero, IntPtr.Zero, false,
                    0x08000000 | 0x00000004 | 0x00000400, block, start.WorkingDirectory, ref startup, out process)) throw new Win32Exception();
            } finally { Marshal.FreeHGlobal(block); }
            try {
                if (!Native.AssignProcessToJobObject(handle, process.process)) { Native.TerminateProcess(process.process, 1); throw new Win32Exception(); }
                if (Native.ResumeThread(process.thread) == UInt32.MaxValue) { Native.TerminateProcess(process.process, 1); throw new Win32Exception(); }
                return Process.GetProcessById((int)process.pid);
            } finally { Native.CloseHandle(process.thread); Native.CloseHandle(process.process); }
        }
    }
    internal void Terminate() { lock (gate) { if (handle != IntPtr.Zero) { Native.CloseHandle(handle); handle = IntPtr.Zero; } } }
    public void Dispose() { lock (gate) { disposed = true; Terminate(); } }
}
internal sealed class ShortcutSettings {
    internal bool portraitOnCards, hoverBlueEdge;
    internal bool draftRankEnabled=true, draftRankFrame, draftTeamOnRows;
    internal int draftRankFrameWidth=2;
    internal const int DefaultBookKey=0xC0;
    internal int bookKey=DefaultBookKey;
    internal static bool AllowedBookKey(int k) {
        return (k>=0x41 && k<=0x5A) || (k>=0x30 && k<=0x39) || (k>=0x70 && k<=0x7B)
            || (k>=0xBA && k<=0xC0) || (k>=0xDB && k<=0xDE) || k==0xE2;
    }
    static bool WholeSetting(string raw, int min, int max, out int value) {
        value=0;
        if(Int32.TryParse(raw,System.Globalization.NumberStyles.Integer,System.Globalization.CultureInfo.InvariantCulture,out value))
            return value>=min && value<=max;
        double number;
        if(Double.TryParse(raw,System.Globalization.NumberStyles.Float,System.Globalization.CultureInfo.InvariantCulture,out number)
            && !Double.IsNaN(number) && !Double.IsInfinity(number) && Math.Floor(number)==number
            && number>=min && number<=max) {
            value=(int)number;
            return true;
        }
        return false;
    }
    internal bool recommendationSound=true;
    internal bool team=true, routes=true, loading=true, tab=true, shop=true;
    internal bool rankedStats=true, rankedSgp=true, rankedJunglerScout=true, rankedBpCounter=true, rankedBpRunes=true, rankedBpComp=true, rankedMatchupCard=true, rankedLedger=true, rankedAutoUpdate=true;
    internal bool rankedSpellStopwatch, rankedCustomPractice;
    internal string rankedCounterSource="dual";
    internal string effect="full";
    internal int volume=100;
    static bool DefaultOn(XmlElement node) { return node==null || node.GetAttribute("type")!="boolean" || node.InnerText!="false"; }
    // The .NET JSON reader exposes a typed XML tree. Edit only our own keys so
    // unrelated JSON values, including nested values, retain their types.
    readonly XmlDocument document = new XmlDocument();
    internal static ShortcutSettings Load(string path) {
        var settings = new ShortcutSettings();
        if (!File.Exists(path)) return settings;
        byte[] json = Encoding.UTF8.GetBytes(File.ReadAllText(path, Encoding.UTF8));
        using (var reader = JsonReaderWriterFactory.CreateJsonReader(json, XmlDictionaryReaderQuotas.Max))
            settings.document.Load(reader);
        var root = settings.document.DocumentElement;
        if (root == null || root.GetAttribute("type") != "object") throw new SerializationException("设置文件格式有误。");
        settings.portraitOnCards=ExplicitlyEnabled(root["champion_portrait_on_cards"]);
        settings.hoverBlueEdge=ExplicitlyEnabled(root["card_hover_blue_edge"]);
        var key=root["playbook_key"];
        int vk;
        if(key!=null && key.GetAttribute("type")=="number" && WholeSetting(key.InnerText,1,254,out vk) && AllowedBookKey(vk))
            settings.bookKey=vk;
        settings.draftRankEnabled=DefaultOn(root["draft_rank_enabled"]);
        settings.draftRankFrame=ExplicitlyEnabled(root["draft_rank_frame"]);
        var width=root["draft_rank_frame_width"];
        int pixels;
        if(width!=null && width.GetAttribute("type")=="number" && WholeSetting(width.InnerText,1,5,out pixels))
            settings.draftRankFrameWidth=pixels;
        settings.team=DefaultOn(root["draft_team_enabled"]);
        settings.draftTeamOnRows=ExplicitlyEnabled(root["draft_team_on_rows"]);
        settings.routes=DefaultOn(root["draft_routes_enabled"]);
        settings.loading=DefaultOn(root["loading_stats_enabled"]);
        settings.tab=DefaultOn(root["tab_strip_enabled"]);
        settings.shop=DefaultOn(root["shop_panel_enabled"]);
        settings.rankedStats=DefaultOn(root["ranked_stats_enabled"]);
        settings.rankedSgp=DefaultOn(root["ranked_sgp_enabled"]);
        settings.rankedJunglerScout=DefaultOn(root["ranked_jungler_scout_enabled"]);
        settings.rankedBpCounter=DefaultOn(root["ranked_bp_counter_enabled"]);
        settings.rankedBpRunes=DefaultOn(root["ranked_bp_runes_enabled"]);
        settings.rankedBpComp=DefaultOn(root["ranked_bp_comp_enabled"]);
        settings.rankedMatchupCard=DefaultOn(root["ranked_matchup_card_enabled"]);
        settings.rankedLedger=DefaultOn(root["ranked_ledger_enabled"]);
        settings.rankedAutoUpdate=DefaultOn(root["ranked_auto_update_enabled"]);
        settings.rankedSpellStopwatch=ExplicitlyEnabled(root["ranked_spell_stopwatch_enabled"]);
        settings.rankedCustomPractice=ExplicitlyEnabled(root["ranked_custom_practice_enabled"]);
        var src=root["ranked_counter_source"];
        if(src!=null && src.GetAttribute("type")=="string" && (src.InnerText=="dual" || src.InnerText=="qq101" || src.InnerText=="opgg")) settings.rankedCounterSource=src.InnerText;
        var effect=root["choice_effect_mode"];
        if(effect!=null && effect.GetAttribute("type")=="string" && (effect.InnerText=="off" || effect.InnerText=="static")) settings.effect=effect.InnerText;
        var volume=root["recommendation_volume"];
        int v;
        if(volume!=null && volume.GetAttribute("type")=="number" && WholeSetting(volume.InnerText,0,100,out v)) settings.volume=v;
        var sound=root["recommendation_sound"];
        settings.recommendationSound=sound==null || sound.GetAttribute("type")!="boolean" || sound.InnerText!="false";
        return settings;
    }
    static bool ExplicitlyEnabled(XmlElement node) {
        return node!=null && node.GetAttribute("type")=="boolean" && node.InnerText=="true";
    }
    void SetValue(string name, string type, string value) {
        var root = document.DocumentElement;
        var node = root[name] ?? (XmlElement)root.AppendChild(document.CreateElement(name));
        node.SetAttribute("type", type);
        node.InnerText = value;
    }
    internal void Save(string path) {
        if (document.DocumentElement == null) {
            document.LoadXml("<root type='object'/>");
            SetValue("language", "string", "zh-CN");
        }
        var root = document.DocumentElement;
        foreach (string retired in new [] {"playbookPickPlacement", "playbookTabPlacement", "game_badge_position"})
            if (root[retired] != null) root.RemoveChild(root[retired]);
        SetValue("champion_portrait_on_cards", "boolean", portraitOnCards ? "true" : "false");
        SetValue("card_hover_blue_edge", "boolean", hoverBlueEdge ? "true" : "false");
        SetValue("playbook_key", "number", bookKey.ToString(System.Globalization.CultureInfo.InvariantCulture));
        SetValue("draft_rank_enabled","boolean",draftRankEnabled?"true":"false");
        SetValue("draft_rank_frame", "boolean", draftRankFrame ? "true" : "false");
        SetValue("draft_rank_frame_width", "number", draftRankFrameWidth.ToString(System.Globalization.CultureInfo.InvariantCulture));
        SetValue("draft_team_enabled","boolean",team?"true":"false");
        SetValue("draft_team_on_rows", "boolean", draftTeamOnRows ? "true" : "false");
        SetValue("draft_routes_enabled","boolean",routes?"true":"false");
        SetValue("loading_stats_enabled","boolean",loading?"true":"false");
        SetValue("tab_strip_enabled","boolean",tab?"true":"false");
        SetValue("shop_panel_enabled","boolean",shop?"true":"false");
        SetValue("ranked_stats_enabled","boolean",rankedStats?"true":"false");
        SetValue("ranked_sgp_enabled","boolean",rankedSgp?"true":"false");
        SetValue("ranked_jungler_scout_enabled","boolean",rankedJunglerScout?"true":"false");
        SetValue("ranked_bp_counter_enabled","boolean",rankedBpCounter?"true":"false");
        SetValue("ranked_bp_runes_enabled","boolean",rankedBpRunes?"true":"false");
        SetValue("ranked_bp_comp_enabled","boolean",rankedBpComp?"true":"false");
        SetValue("ranked_matchup_card_enabled","boolean",rankedMatchupCard?"true":"false");
        SetValue("ranked_ledger_enabled","boolean",rankedLedger?"true":"false");
        SetValue("ranked_auto_update_enabled","boolean",rankedAutoUpdate?"true":"false");
        SetValue("ranked_spell_stopwatch_enabled","boolean",rankedSpellStopwatch?"true":"false");
        SetValue("ranked_custom_practice_enabled","boolean",rankedCustomPractice?"true":"false");
        SetValue("ranked_counter_source","string",rankedCounterSource);
        SetValue("choice_effect_mode","string",effect);
        SetValue("recommendation_volume","number",volume.ToString(System.Globalization.CultureInfo.InvariantCulture));
        SetValue("recommendation_sound", "boolean", recommendationSound ? "true" : "false");
        WriteDocument(path);
    }
    void WriteDocument(string path) {
        string temp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try {
            using (var file = new FileStream(temp, FileMode.CreateNew, FileAccess.Write))
            using (var writer = JsonReaderWriterFactory.CreateJsonWriter(file))
                document.WriteTo(writer);
            if (File.Exists(path)) File.Replace(temp, path, null); else File.Move(temp, path);
        } finally { if (File.Exists(temp)) File.Delete(temp); }
    }
}
internal static class Native {
    [DllImport("user32.dll")] internal static extern bool GetClientRect(IntPtr window, out TrayNative.Rect rect);
    [DllImport("user32.dll")] internal static extern bool IsIconic(IntPtr window);
    [DllImport("user32.dll")] internal static extern IntPtr GetWindow(IntPtr window, uint command);
    [DllImport("user32.dll")] internal static extern uint GetWindowThreadProcessId(IntPtr window, out uint pid);
    [DllImport("shcore.dll")] internal static extern int GetDpiForMonitor(IntPtr monitor,int type,out uint x,out uint y);
    [DllImport("user32.dll")] internal static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] internal static extern bool SetProcessDpiAwarenessContext(IntPtr context);
    [DllImport("user32.dll")] internal static extern bool SetProcessDPIAware();
    [DllImport("dwmapi.dll")] internal static extern int DwmSetWindowAttribute(IntPtr hwnd, int attribute, ref int value, int size);
    [DllImport("user32.dll")] internal static extern bool SetForegroundWindow(IntPtr hwnd);
    [DllImport("user32.dll")] internal static extern bool ReleaseCapture();
    [DllImport("user32.dll")] internal static extern IntPtr SendMessage(IntPtr hwnd, int message, IntPtr wparam, IntPtr lparam);
    [DllImport("user32.dll")] internal static extern bool ShowWindow(IntPtr hwnd, int command);
    [StructLayout(LayoutKind.Sequential)] internal struct Startup {
        internal int cb; internal IntPtr reserved, desktop, title;
        internal uint x, y, xSize, ySize, xChars, yChars, fill, flags;
        internal ushort showWindow, reserved2; internal IntPtr reserved3, stdin, stdout, stderr;
    }
    [StructLayout(LayoutKind.Sequential)] internal struct ProcessInfo { internal IntPtr process, thread; internal uint pid, tid; }
    [StructLayout(LayoutKind.Sequential)] internal struct BasicLimits {
        internal long PerProcessUserTimeLimit, PerJobUserTimeLimit; internal uint LimitFlags;
        internal UIntPtr MinimumWorkingSetSize, MaximumWorkingSetSize; internal uint ActiveProcessLimit;
        internal UIntPtr Affinity; internal uint PriorityClass, SchedulingClass;
    }
    [StructLayout(LayoutKind.Sequential)] internal struct IoCounters { internal ulong read, write, other, readBytes, writeBytes, otherBytes; }
    [StructLayout(LayoutKind.Sequential)] internal struct JobLimits {
        internal BasicLimits BasicLimitInformation; internal IoCounters IoInfo;
        internal UIntPtr ProcessMemoryLimit, JobMemoryLimit, PeakProcessMemoryUsed, PeakJobMemoryUsed;
    }
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] internal static extern IntPtr CreateJobObject(IntPtr security, string name);
    [DllImport("kernel32.dll", SetLastError = true)] internal static extern bool SetInformationJobObject(IntPtr job, int kind, ref JobLimits limits, uint size);
    [DllImport("kernel32.dll", SetLastError = true)] internal static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] internal static extern bool CreateProcess(string app, StringBuilder command, IntPtr processAttributes, IntPtr threadAttributes, bool inheritHandles, uint flags, IntPtr environment, string directory, ref Startup startup, out ProcessInfo process);
    [DllImport("kernel32.dll")] internal static extern uint ResumeThread(IntPtr thread);
    [DllImport("kernel32.dll")] internal static extern bool TerminateProcess(IntPtr process, uint code);
    [DllImport("kernel32.dll")] internal static extern bool CloseHandle(IntPtr handle);
}
