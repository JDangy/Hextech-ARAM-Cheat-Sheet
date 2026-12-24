using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using Microsoft.Win32;

internal static partial class LeagueAutoStart {
    internal const string WatchArgument = "--watch-league";
    internal const string StartArgument = "--league-auto-start";
    internal const string ManagedInstanceMutex = @"Local\LOLHextechAssistant.LeagueManaged.v1";
    internal const string StopEvent = @"Local\LOLHextechAssistant.LeagueManaged.Stop.v1";
    internal const string ActiveMatchEvent = @"Local\LOLHextechAssistant.LeagueManaged.ActiveMatch.v1";
    internal const string RecentMatchEvent = @"Local\LOLHextechAssistant.LeagueManaged.RecentMatch.v2";
    const string ClosingEvent = @"Local\LOLHextechAssistant.LeagueManaged.Closing.v1";
    const string PreferenceKey = @"Software\LOLHextechAssistant\LeagueIntegration";
    const string LaunchPreference = "LaunchWithLeague";
    const string ExitPreference = "ExitWithLeague";
    static EventWaitHandle closingSignal;

    enum LaunchChoice { Disabled = 0, Enabled = 1, RetryDefault = 2 }

    const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
    const string RunName = "LOLHextechAssistant.LeagueWatcher";
    const string ApprovalKey = @"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run";
    const string DesktopMutex = @"Local\LOLHextechAssistant.Desktop.v1";
    const string WatchMutex = @"Local\LOLHextechAssistant.LeagueWatcher.v1";
    const string SettingsMutex = @"Local\LOLHextechAssistant.LeagueWatcher.Settings.v1";
    const string ChangedEvent = @"Local\LOLHextechAssistant.LeagueWatcher.Changed.v1";
    const int PollMs = 2500;

    static string Executable { get { return Path.GetFullPath(Assembly.GetExecutingAssembly().Location); } }

    internal static string RegisteredTarget(string command) {
        string suffix = "\" " + WatchArgument;
        if (String.IsNullOrEmpty(command) || command[0] != '"' ||
            !command.EndsWith(suffix, StringComparison.OrdinalIgnoreCase) || command.Length <= suffix.Length + 1) return null;
        string target = command.Substring(1, command.Length - suffix.Length - 1);
        if (target.IndexOf('"') >= 0 || !Path.IsPathRooted(target)) return null;
        return target;
    }

    static string ReadCommand() {
        using (RegistryKey key = Registry.CurrentUser.OpenSubKey(RunKey)) {
            return key == null ? null : key.GetValue(RunName) as string;
        }
    }

    internal static bool IsEnabled() { return RegisteredTarget(ReadCommand()) != null; }

    static bool DisabledByWindows() {
        using (RegistryKey key = Registry.CurrentUser.OpenSubKey(ApprovalKey)) {
            byte[] value = key == null ? null : key.GetValue(RunName) as byte[];
            return value != null && value.Length > 0 && (value[0] == 3 || value[0] == 7);
        }
    }

    // A health check may only use this executable's existing registration. In particular,
    // an older desktop must never change a newer binding or execute an arbitrary Run value.
    internal static bool RestoreMissingWatcher() {
        if (MutexExists(WatchMutex)) return false;
        using (var guard = new Mutex(false, SettingsMutex)) {
            if (!Enter(guard, 0)) return false;
            try {
                if (!SamePath(RegisteredTarget(ReadCommand()), Executable) ||
                    ReadLaunchChoice() == LaunchChoice.Disabled || DisabledByWindows() ||
                    MutexExists(WatchMutex)) return false;
                StartSelf(WatchArgument);
                return true;
            } finally { guard.ReleaseMutex(); }
        }
    }

    // Owned by the desktop (manual or automatic), never by the watcher or preview.
    // No additional autostart entry, service or permanent companion process.
    internal sealed class WatcherHealth : IDisposable {
        const int IntervalMs = 10000;
        readonly Timer timer;
        readonly Action<string> log;
        int checking, disposed, attempts, skip;
        internal WatcherHealth(Action<string> log) {
            this.log = log;
            timer = new Timer(Check, null, IntervalMs, IntervalMs);
        }
        void Check(object state) {
            if (Interlocked.Exchange(ref checking, 1) != 0) return;
            try {
                if (Volatile.Read(ref disposed) != 0) return;
                if (MutexExists(WatchMutex)) {
                    if (attempts > 0) log("league watcher: recovery confirmed");
                    attempts = skip = 0;
                    return;
                }
                if (skip > 0) { --skip; return; }
                if (RestoreMissingWatcher()) {
                    log("league watcher: missing, started recovery");
                    if (++attempts >= 3) skip = 5;
                } else attempts = 0;
            } catch (Exception ex) {
                log("league watcher: recovery failed " + ex.GetType().Name + " " + ex.Message);
                if (++attempts >= 3) skip = 5;
            } finally { Volatile.Write(ref checking, 0); }
        }
        public void Dispose() {
            Interlocked.Exchange(ref disposed, 1);
            timer.Dispose();
        }
    }

    internal static bool IsExitWithLeagueEnabled() {
        using (RegistryKey key = Registry.CurrentUser.OpenSubKey(PreferenceKey)) {
            object value = key == null ? null : key.GetValue(ExitPreference);
            return !(value is int) || (int)value == 1;
        }
    }

    internal static void SetExitWithLeague(bool enabled) {
        using (RegistryKey key = Registry.CurrentUser.CreateSubKey(PreferenceKey)) {
            key.SetValue(ExitPreference, enabled ? 1 : 0, RegistryValueKind.DWord);
        }
        NotifyWatcher();
    }

    static bool SamePath(string a, string b) {
        return String.Equals(a, b, StringComparison.OrdinalIgnoreCase);
    }

    static bool Enter(Mutex mutex, int timeout) {
        try { return mutex.WaitOne(timeout); }
        catch (AbandonedMutexException) { return true; }
    }

    static bool MutexExists(string name) {
        try { using (Mutex.OpenExisting(name)) return true; }
        catch (WaitHandleCannotBeOpenedException) { return false; }
        catch (UnauthorizedAccessException) { return true; }
    }

    static void NotifyWatcher() {
        try {
            using (EventWaitHandle change = EventWaitHandle.OpenExisting(ChangedEvent)) change.Set();
        } catch (WaitHandleCannotBeOpenedException) { }
    }

    static bool? ReadEvent(string name) {
        try {
            using (var ev = EventWaitHandle.OpenExisting(name)) return ev.WaitOne(0);
        } catch (WaitHandleCannotBeOpenedException) { return null; }
          catch (UnauthorizedAccessException) { return true; }
    }

    static bool EventSet(string name, bool unavailable) {
        return ReadEvent(name) ?? unavailable;
    }

    // Called by the automatic desktop on its UI thread immediately before its ordinary shutdown.
    internal static bool CanHonorStop() {
        if (!MutexExists(ManagedInstanceMutex) || !IsEnabled() || !IsExitWithLeagueEnabled() ||
            (EventSet(ActiveMatchEvent, true) || EventSet(RecentMatchEvent, false))) return false;
        uint session; LeagueProcesses processes;
        if (!ProcessIdToSessionId(GetCurrentProcessId(), out session) ||
            !ReadLeagueProcesses(session, 0, null, out processes) || processes.Present) return false;
        // Kept until process exit. If League restarts while the desktop is draining workers, the
        // new start edge must wait for the old desktop mutex instead of being consumed by it.
        if (closingSignal == null)
            closingSignal = new EventWaitHandle(true, EventResetMode.ManualReset, ClosingEvent);
        return true;
    }

    static void StartSelf(string argument) {
        var info = new ProcessStartInfo(Executable, argument);
        info.WorkingDirectory = Path.GetDirectoryName(Executable);
        info.UseShellExecute = false;
        info.CreateNoWindow = true;
        using (Process child = Process.Start(info)) {
            if (child == null) throw new InvalidOperationException("未能启动英雄联盟检测进程。");
        }
    }

    internal static void SetEnabled(bool enabled) { Configure(enabled, false, true); }

    // A fresh profile starts following League on its first successful launch.
    // Upgrades migrate an existing registration and keep an existing off choice.
    internal static void RefreshEnabledRegistration(bool newProfile) { Configure(true, !newProfile, false); }

    static LaunchChoice? ReadLaunchChoice() {
        using (RegistryKey key = Registry.CurrentUser.OpenSubKey(PreferenceKey)) {
            object value = key == null ? null : key.GetValue(LaunchPreference);
            return value is int ? (LaunchChoice?)(int)value : null;
        }
    }

    static void SaveLaunchChoice(LaunchChoice choice) {
        using (RegistryKey key = Registry.CurrentUser.CreateSubKey(PreferenceKey)) {
            key.SetValue(LaunchPreference, (int)choice, RegistryValueKind.DWord);
        }
    }

    static void Configure(bool enabled, bool existingOnly, bool userChoice) {
        using (var guard = new Mutex(false, SettingsMutex)) {
            if (!Enter(guard, 5000)) throw new IOException("启动设置正由另一个助手进程更新。");
            try {
                string previous = ReadCommand();
                string oldTarget = RegisteredTarget(previous);
                LaunchChoice? choice = ReadLaunchChoice();
                if (!userChoice && (choice == LaunchChoice.Disabled || DisabledByWindows())) return;
                if (enabled && userChoice && DisabledByWindows())
                    throw new InvalidOperationException("请先在 Windows 启动应用中允许助手启动。");
                if (existingOnly && oldTarget == null && choice != LaunchChoice.RetryDefault) return;
                if (!enabled) {
                    SaveLaunchChoice(LaunchChoice.Disabled);
                    if (oldTarget != null) {
                        using (RegistryKey key = Registry.CurrentUser.OpenSubKey(RunKey, true)) {
                            if (key != null) key.DeleteValue(RunName, false);
                        }
                        NotifyWatcher();
                    }
                    return;
                }
                if (!userChoice && !existingOnly && oldTarget == null && choice != LaunchChoice.RetryDefault) {
                    SaveLaunchChoice(LaunchChoice.RetryDefault);
                    choice = LaunchChoice.RetryDefault;
                }
                bool saveEnabled = userChoice || choice == LaunchChoice.RetryDefault;
                bool changed = !SamePath(oldTarget, Executable);
                if (!changed && MutexExists(WatchMutex)) {
                    if (saveEnabled) SaveLaunchChoice(LaunchChoice.Enabled);
                    return;
                }
                string command = "\"" + Executable + "\" " + WatchArgument;
                if (command.Length > 260) throw new IOException("此 EXE 路径超出 Windows 登录启动项的长度限制，请移到较短的目录。");
                if (changed) {
                    using (RegistryKey key = Registry.CurrentUser.CreateSubKey(RunKey)) {
                        key.SetValue(RunName, command, RegistryValueKind.String);
                    }
                }
                try {
                    // Start the successor before waking the predecessor. It waits for the same lock.
                    StartSelf(WatchArgument);
                } catch {
                    if (changed) {
                        using (RegistryKey key = Registry.CurrentUser.OpenSubKey(RunKey, true)) {
                            if (previous == null) key.DeleteValue(RunName, false);
                            else key.SetValue(RunName, previous, RegistryValueKind.String);
                        }
                    }
                    throw;
                }
                if (changed) NotifyWatcher();
                if (saveEnabled) SaveLaunchChoice(LaunchChoice.Enabled);
            } finally { guard.ReleaseMutex(); }
        }
    }

    internal sealed class LaunchEdges {
        const long GapMs = 7500;
        long absentSince = -1, gameAbsentSince = -1;
        bool seenSession;
        int previousGame;
        internal int MainPid { get; private set; }

        internal bool Observe(bool client, int gamePid, long now, int mainPid = 0) {
            if (gamePid == 0 && gameAbsentSince < 0) gameAbsentSince = now;
            if (!client && gamePid == 0) {
                if (absentSince < 0) absentSince = now;
                return false;
            }
            bool newSession = !seenSession || (absentSince >= 0 && now - absentSince >= GapMs);
            // WeGame may keep Ux alive across a restart. Only a different main client
            // proves a replacement; refreshing the client during a live match is not a new session.
            bool replacedClient = gamePid == 0 && mainPid != 0 && MainPid != 0 && mainPid != MainPid;
            bool newMatch = gamePid != 0 && (previousGame != gamePid ||
                (gameAbsentSince >= 0 && now - gameAbsentSince >= GapMs));
            // A Ux-only *new* session has consumed its edge. Its first main PID establishes a baseline.
            // Within a continuing session, retain the baseline through Ux-only samples.
            if (newSession || mainPid != 0) MainPid = mainPid;
            seenSession = true;
            absentSince = -1;
            if (gamePid != 0) { previousGame = gamePid; gameAbsentSince = -1; }
            return newSession || newMatch || replacedClient;
        }
    }

    // Owned by one automatic desktop. Its event survives watcher handover, and dies with the desktop.
    internal sealed class MatchHistory {
        long lastGame = -1;
        internal void Observe(long now, bool game, bool confirmedLobby) {
            if (game) lastGame = now;
            else if (confirmedLobby) lastGame = -1;
        }
        internal bool Recent(long now) {
            return lastGame >= 0 && now - lastGame < ExitPolicy.ReconnectGraceMs;
        }
    }

    internal sealed class ExitPolicy {
        internal const long ClientGraceMs = 30000;
        internal const long ReconnectGraceMs = 15 * 60 * 1000;
        long previousSample = -1, absentSince = -1;
        MatchHistory legacyHistory = new MatchHistory();
        bool previousLease;

        internal bool Observe(bool reliable, bool client, int game, bool matchLease, bool canStop, long now,
                              bool? desktopRecent = null, bool newLobby = false) {
            if (!reliable || (previousSample >= 0 && now - previousSample > 3 * PollMs))
                absentSince = -1;
            previousSample = now;
            if (!canStop) {
                legacyHistory.Observe(now, false, true);
                absentSince = -1;
                previousLease = false;
                return false;
            }
            if (!reliable) return false;
            // Older desktops have only the short heartbeat. A continuing lease cannot restart
            // a full grace period; a new client generation without a game releases old evidence.
            legacyHistory.Observe(now, game != 0 || (matchLease && !previousLease), newLobby && !matchLease);
            previousLease = matchLease;
            if (client || game != 0) {
                absentSince = -1;
                return false;
            }
            if (absentSince < 0) absentSince = now;
            return !matchLease && !(desktopRecent ?? legacyHistory.Recent(now)) &&
                   now - absentSince >= ClientGraceMs;
        }
    }

    static void RequestGracefulExit() {
        try {
            using (var stop = EventWaitHandle.OpenExisting(StopEvent)) stop.Set();
        } catch (WaitHandleCannotBeOpenedException) { }
          catch (UnauthorizedAccessException) { }
    }

    internal static int RunWatcher(Action<string> log) {
        try { return Watch(log); }
        catch (Exception ex) {
            log("league watcher: stopped with " + ex.GetType().Name + " " + ex.Message);
            return 1;
        }
    }

    static int Watch(Action<string> log) {
        string self = Executable;
        if (!SamePath(RegisteredTarget(ReadCommand()), self)) return 0;
        using (var guard = new Mutex(false, WatchMutex))
        using (var change = new EventWaitHandle(false, EventResetMode.AutoReset, ChangedEvent)) {
            if (!Enter(guard, 10000)) return 0;
            try {
                uint session;
                if (!ProcessIdToSessionId(GetCurrentProcessId(), out session)) return 1;
                log("league watcher: started pid=" + GetCurrentProcessId());
                var edges = new LaunchEdges();
                var exit = new ExitPolicy();
                bool restartAfterClose = false;
                int retriesLeft = 0;
                long nextStopRequest = 0;
                var clock = Stopwatch.StartNew();
                while (SamePath(RegisteredTarget(ReadCommand()), self)) {
                    LeagueProcesses processes;
                    bool reliable = ReadLeagueProcesses(session, edges.MainPid, null, out processes);
                    bool managed = MutexExists(ManagedInstanceMutex);
                    bool protectedMatch = managed && EventSet(ActiveMatchEvent, true);
                    long now = clock.ElapsedMilliseconds;
                    bool edge = reliable && edges.Observe(processes.Client, processes.GamePid, now, processes.MainPid);
                    bool? recent = managed ? ReadEvent(RecentMatchEvent) : null;
                    if (exit.Observe(reliable, processes.Client, processes.GamePid, protectedMatch,
                                     managed && IsExitWithLeagueEnabled(), now, recent,
                                     edge && processes.Client && processes.GamePid == 0)) {
                        if (now >= nextStopRequest) {
                            RequestGracefulExit();
                            nextStopRequest = now + 15000;
                        }
                    } else nextStopRequest = 0;
                    bool present = processes.Present;
                    bool closing = reliable && present && EventSet(ClosingEvent, false);
                    if (closing) restartAfterClose = true;
                    if (reliable && !present) { restartAfterClose = false; retriesLeft = 0; }
                    if (edge) retriesLeft = 2;
                    if (reliable && present && (edge || restartAfterClose)) {
                        // Serialize this last check against disable/migration. The child's desktop mutex
                        // resolves an ordinary manual launch arriving after this check.
                        using (var settings = new Mutex(false, SettingsMutex)) {
                            if (Enter(settings, 3000)) {
                                try {
                                    bool desktop = MutexExists(DesktopMutex);
                                    restartAfterClose = desktop && closing;
                                    if (SamePath(RegisteredTarget(ReadCommand()), self) && !desktop) {
                                        try {
                                            StartSelf(StartArgument);
                                            log("league watcher: requested desktop client=" + processes.MainPid + " game=" + processes.GamePid);
                                        } catch (Exception ex) {
                                            if (!(ex is Win32Exception || ex is IOException || ex is InvalidOperationException)) throw;
                                            log("league watcher: desktop launch failed " + ex.Message);
                                            restartAfterClose = retriesLeft-- > 0;
                                        }
                                    }
                                } finally { settings.ReleaseMutex(); }
                            } else restartAfterClose = true;
                        }
                    }
                    change.WaitOne(PollMs);
                }
                log("league watcher: binding changed or disabled pid=" + GetCurrentProcessId());
            } finally { guard.ReleaseMutex(); }
        }
        return 0;
    }

    // One Toolhelp snapshot per poll. Image paths are queried only on demand by the settings page.
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct ProcessEntry {
        internal uint size, usages, pid;
        internal UIntPtr heap;
        internal uint module, threads, parent;
        internal int priority;
        internal uint flags;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] internal string image;
    }
    [DllImport("kernel32.dll")] static extern IntPtr CreateToolhelp32Snapshot(uint flags, uint pid);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode)] static extern bool Process32FirstW(IntPtr snap, ref ProcessEntry entry);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)] static extern bool Process32NextW(IntPtr snap, ref ProcessEntry entry);
    [DllImport("kernel32.dll")] static extern bool ProcessIdToSessionId(uint pid, out uint session);
    [DllImport("kernel32.dll")] static extern uint GetCurrentProcessId();
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll")] static extern IntPtr OpenProcess(uint access, bool inheritHandle, uint pid);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode)] static extern bool QueryFullProcessImageNameW(IntPtr handle, uint flags, StringBuilder path, ref uint length);

    internal static string ProcessImagePath(int pid) {
        if (pid <= 0) return null;
        IntPtr process = OpenProcess(0x1000, false, (uint)pid);
        if (process == IntPtr.Zero) return null;
        try {
            uint length = 32768;
            var path = new StringBuilder((int)length);
            return QueryFullProcessImageNameW(process, 0, path, ref length) ? path.ToString() : null;
        } finally { CloseHandle(process); }
    }

    internal struct LeagueProcesses {
        internal bool Client;
        internal int MainPid, GamePid;
        internal bool Present { get { return Client || GamePid != 0; } }

        internal void AddMain(int pid, int trackedMain) {
            // During handover both mains can appear in either enumeration order.
            if (MainPid == 0 || pid == trackedMain || (MainPid != trackedMain && pid < MainPid)) MainPid = pid;
        }
    }

    static bool ReadLeagueProcesses(uint session, int trackedMain, List<string> images, out LeagueProcesses processes) {
        processes = new LeagueProcesses();
        IntPtr snapshot = CreateToolhelp32Snapshot(2, 0);
        if (snapshot == new IntPtr(-1)) return false;
        try {
            bool unresolvedSession = false, uncertainMain = false;
            var entry = new ProcessEntry { size = (uint)Marshal.SizeOf(typeof(ProcessEntry)) };
            if (!Process32FirstW(snapshot, ref entry)) return false;
            do {
                bool isGame = SamePath(entry.image, "League of Legends.exe");
                bool isMain = SamePath(entry.image, "LeagueClient.exe");
                if (!isGame && !isMain && !SamePath(entry.image, "LeagueClientUx.exe")) continue;
                uint found;
                if (!ProcessIdToSessionId(entry.pid, out found)) {
                    unresolvedSession = true;
                    if (isGame || (isMain && entry.pid == (uint)trackedMain)) uncertainMain = true;
                    continue;
                }
                if (found != session) continue;
                if (isGame) {
                    if (processes.GamePid == 0 || entry.pid < (uint)processes.GamePid) processes.GamePid = (int)entry.pid;
                } else {
                    processes.Client = true;
                    if (isMain) processes.AddMain((int)entry.pid, trackedMain);
                }
                if (images != null) {
                    IntPtr process = OpenProcess(0x1000, false, entry.pid);
                    if (process == IntPtr.Zero) continue;
                    try {
                        uint length = 32768;
                        var path = new StringBuilder((int)length);
                        if (QueryFullProcessImageNameW(process, 0, path, ref length)) images.Add(path.ToString());
                    } finally { CloseHandle(process); }
                }
            } while (Process32NextW(snapshot, ref entry));
            // Closing the assistant requires evidence that *all* matching processes are gone.
            // A partial enumeration or a matching PID with unreadable session is inconclusive.
            bool complete = Marshal.GetLastWin32Error() == 18;
            if (!complete || uncertainMain) processes.MainPid = 0;
            return processes.Present || (!unresolvedSession && complete);
        } finally { CloseHandle(snapshot); }
    }

    internal static string DisplayConfig() {
        string fixture=Environment.GetEnvironmentVariable("LOL_GAME_CFG");
        if (!String.IsNullOrWhiteSpace(fixture)) return fixture;
        uint session;
        LeagueProcesses processes;
        var images=new List<string>();
        if (!ProcessIdToSessionId(GetCurrentProcessId(),out session) ||
            !ReadLeagueProcesses(session,0,images,out processes)) return null;
        var paths=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (string image in images) {
            bool game=SamePath(Path.GetFileName(image),"League of Legends.exe");
            if (game) paths.Add(Path.Combine(Path.GetDirectoryName(image),@"Config\game.cfg"));
            else if (processes.GamePid==0) {
                string root=InstallRoot(image);
                if (root!=null) paths.Add(Path.Combine(root,@"Game\Config\game.cfg"));
            }
        }
        if (!processes.Present) {
            // The link target may belong to a different install. Don't display
            // a definitive mode until we know which client is in use.
            var roots = new List<string>(DefaultInstallLocations());
            roots.Add(DetectInstall());
            try {
                using (var key=Registry.CurrentUser.OpenSubKey(PreferenceKey))
                    if (key!=null) roots.Add(InstallRoot(key.GetValue("LinkClientImage") as string));
            } catch (System.Security.SecurityException) { }
              catch (UnauthorizedAccessException) { }
              catch (IOException) { }
            foreach (string root in roots) {
                if (String.IsNullOrWhiteSpace(root)) continue;
                string path=Path.Combine(root,@"Game\Config\game.cfg");
                if (File.Exists(path) && File.Exists(Path.Combine(root,@"Game\League of Legends.exe")))
                    paths.Add(Path.GetFullPath(path));
            }
        }
        return paths.Count==1 ? new List<string>(paths)[0] : null;
    }

    internal static string DetectInstall() {
        uint session;
        if (ProcessIdToSessionId(GetCurrentProcessId(), out session)) {
            var images = new List<string>(); LeagueProcesses processes;
            ReadLeagueProcesses(session, 0, images, out processes);
            foreach (string image in images) {
                string root = InstallRoot(image);
                if (root != null) return root;
            }
        }

        string metadata = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
            @"Riot Games\Metadata\league_of_legends.live\league_of_legends.live.product_settings.yaml");
        try {
            if (File.Exists(metadata)) {
                foreach (string line in File.ReadLines(metadata)) {
                    const string field = "product_install_full_path:";
                    if (!line.TrimStart().StartsWith(field, StringComparison.Ordinal)) continue;
                    string root = InstallRoot(line.TrimStart().Substring(field.Length).Trim().Trim('"','\'').Replace(@"\\", @"\"));
                    if (root != null) return root;
                }
            }
        } catch (IOException) { }
          catch (UnauthorizedAccessException) { }

        foreach (RegistryHive hive in new[] { RegistryHive.CurrentUser, RegistryHive.LocalMachine })
            foreach (RegistryView view in new[] { RegistryView.Registry64, RegistryView.Registry32 }) {
                string root = RegisteredInstall(hive, view);
                if (root != null) return root;
            }
        // WeGame shortcuts also work when its library was moved out of the
        // default directory. Resolve the target only; never execute a shortcut.
        foreach (var folder in new[] { Environment.SpecialFolder.DesktopDirectory,
                Environment.SpecialFolder.CommonDesktopDirectory, Environment.SpecialFolder.Programs,
                Environment.SpecialFolder.CommonPrograms }) {
            string baseDir=Environment.GetFolderPath(folder);
            if (String.IsNullOrWhiteSpace(baseDir)) continue;
            foreach(string file in new[] { "英雄联盟WeGame版.lnk", "英雄联盟.lnk", @"英雄联盟\英雄联盟WeGame版.lnk",
                                            @"英雄联盟\英雄联盟.lnk", "League of Legends.lnk" }) {
                string link=Path.Combine(baseDir,file);
                if (!File.Exists(link)) continue;
                try {
                    dynamic shell=Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell",true));
                    string root = InstallRoot((string)shell.CreateShortcut(link).TargetPath);
                    if (root != null) return root;
                } catch (COMException) { }
                  catch (UnauthorizedAccessException) { }
            }
        }
        foreach (string location in DefaultInstallLocations()) {
            string root = InstallRoot(location);
            if (root != null) return root;
        }
        return null;
    }

    static IEnumerable<string> DefaultInstallLocations() {
        foreach (DriveInfo drive in DriveInfo.GetDrives()) {
            if (drive.DriveType != DriveType.Fixed) continue;
            foreach (string subdir in new[] { @"WeGameApps\英雄联盟", @"WeGameApps\League of Legends",
                         @"WeGameApps\rail_apps\英雄联盟", @"Riot Games\League of Legends", @"腾讯游戏\英雄联盟", "英雄联盟" }) {
                yield return Path.Combine(drive.RootDirectory.FullName, subdir);
            }
        }
    }

    static string RegisteredInstall(RegistryHive hive, RegistryView view) {
        try {
            using (RegistryKey top = RegistryKey.OpenBaseKey(hive, view)) {
                foreach (string sub in new[] { @"Software\Tencent\LOL", @"Software\Tencent\英雄联盟",
                        @"Software\Microsoft\Windows\CurrentVersion\App Paths\LeagueClient.exe" }) {
                    using (RegistryKey key = top.OpenSubKey(sub)) {
                        if (key == null) continue;
                        foreach (string field in new[] { "InstallPath", "InstallDir", "InstallLocation", "Path", "" }) {
                            string result = InstallRoot(key.GetValue(field) as string);
                            if (result != null) return result;
                        }
                    }
                }
                using (RegistryKey uninstall = top.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Uninstall")) {
                    if (uninstall == null) return null;
                    foreach (string id in uninstall.GetSubKeyNames())
                        using (RegistryKey app = uninstall.OpenSubKey(id)) {
                            if (app == null) continue;
                            string label = app.GetValue("DisplayName") as string;
                            if (String.IsNullOrEmpty(label) || (label.IndexOf("英雄联盟", StringComparison.Ordinal) < 0 &&
                                label.IndexOf("League of Legends", StringComparison.OrdinalIgnoreCase) < 0)) continue;
                            string result = InstallRoot(app.GetValue("InstallLocation") as string);
                            if (result != null) return result;
                        }
                }
            }
        } catch (IOException) { }
          catch (UnauthorizedAccessException) { }
          catch (System.Security.SecurityException) { }
        return null;
    }

    internal static string InstallRoot(string location) {
        if (String.IsNullOrWhiteSpace(location)) return null;
        try {
            string path = location.Trim().Trim('"');
            if (!Path.IsPathRooted(path)) return null;
            if (path.EndsWith(".exe", StringComparison.OrdinalIgnoreCase)) path = Path.GetDirectoryName(path);
            if (!Directory.Exists(path)) return null;
            var dir = new DirectoryInfo(path);
            for (int i = 0; dir != null && i < 4; i++, dir = dir.Parent) {
                if (File.Exists(Path.Combine(dir.FullName, @"LeagueClient\LeagueClient.exe"))) return dir.FullName;
                if (File.Exists(Path.Combine(dir.FullName, "LeagueClient.exe"))) {
                    if (dir.Parent != null && SamePath(dir.Name, "LeagueClient")) return dir.Parent.FullName;
                    return dir.FullName;
                }
            }
        } catch (ArgumentException) { }
          catch (NotSupportedException) { }
          catch (IOException) { }
          catch (UnauthorizedAccessException) { }
          catch (System.Security.SecurityException) { }
        return null;
    }
}
