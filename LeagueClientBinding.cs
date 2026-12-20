using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Diagnostics.Eventing.Reader;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Security;
using System.Security.Principal;
using System.Threading;
using Microsoft.Win32;
using Microsoft.Win32.SafeHandles;

internal static partial class LeagueAutoStart {
    internal const string ClientArgument = "--league-client";
    internal const string SetupArgument = "--configure-league-client";
    const string TaskSource = "LOLHextechAssistant.LeagueClient.v1";
    const string ClientArgs = ClientArgument + " $(ClientPid)";
    const string PidField = "Event/EventData/Data[@Name='NewProcessId']";
    const string ClientTarget = "ClientStartExecutable";
    static string UserSid { get { using (var id = WindowsIdentity.GetCurrent()) return id.User.Value; } }
    static string ClientTaskName { get { return "LOLHextechAssistant.LeagueClient." + UserSid; } }

    // Wait on the kernel object, not a PID sampled later. This never opens the
    // game with memory, terminate, debug or write access.
    internal sealed class ClientLifetime : WaitHandle {
        internal readonly int Pid;
        internal ClientLifetime(int pid, IntPtr handle) {
            Pid = pid;
            SafeWaitHandle = new SafeWaitHandle(handle, true);
        }
        sealed class Subscription : IDisposable {
            readonly RegisteredWaitHandle registration;
            int disposed;
            internal Subscription(ClientLifetime client, Action callback) {
                registration = ThreadPool.RegisterWaitForSingleObject(client, delegate {
                    if (Volatile.Read(ref disposed) == 0) callback();
                }, null, Timeout.Infinite, true);
            }
            public void Dispose() {
                Interlocked.Exchange(ref disposed, 1);
                registration.Unregister(null);
            }
        }
        internal IDisposable WhenExited(Action callback) { return new Subscription(this, callback); }
    }

    internal static ClientLifetime OpenClient(string value) {
        int pid;
        if (String.IsNullOrEmpty(value)) return null;
        bool hex = value.StartsWith("0x", StringComparison.OrdinalIgnoreCase);
        if (!Int32.TryParse(hex ? value.Substring(2) : value, hex ? NumberStyles.AllowHexSpecifier : NumberStyles.None,
                            CultureInfo.InvariantCulture, out pid) || pid <= 0) return null;
        IntPtr handle = OpenProcess(0x00100000, false, (uint)pid); // SYNCHRONIZE only
        if (handle == IntPtr.Zero) return null;
        var client = new ClientLifetime(pid, handle);
        uint session;
        LeagueProcesses processes;
        if (ProcessIdToSessionId(GetCurrentProcessId(), out session) &&
            ReadLeagueProcesses(session, pid, null, out processes) && processes.MainPid == pid && !client.WaitOne(0))
            return client;
        client.Dispose();
        return null;
    }

    internal static bool TakeOverClosingDesktop(Mutex desktop, ClientLifetime client) {
        // A manual desktop must not be closed or brought forward. Allow an
        // automatic predecessor to finish draining its workers on a rapid relaunch.
        if (!MutexExists(ManagedInstanceMutex)) {
            if (Enter(desktop, 150)) return !client.WaitOne(0);
            if (!MutexExists(ManagedInstanceMutex)) return false;
        }
        return Enter(desktop, 10000) && !client.WaitOne(0);
    }

    internal static string BoundTarget() {
        using (RegistryKey key = Registry.CurrentUser.OpenSubKey(PreferenceKey))
            return key == null ? null : key.GetValue(ClientTarget) as string;
    }
    internal static bool IsClientTarget() {
        return SamePath(BoundTarget(), Executable) && ReadLaunchChoice() == LaunchChoice.Enabled && !DisabledByWindows();
    }
    internal static bool WantsClient() {
        return ReadLaunchChoice()!=LaunchChoice.Disabled && !DisabledByWindows();
    }

    internal static string ClientImage() {
        string root = DetectInstall();
        if (root == null) return null;
        foreach (string file in new[] { @"LeagueClient\LeagueClient.exe", "LeagueClient.exe" }) {
            string path = Path.GetFullPath(Path.Combine(root, file));
            if (File.Exists(path)) return path;
        }
        return null;
    }

    internal static string ClientQuery(string image) {
        // Windows file names cannot contain a double quote.
        if (String.IsNullOrWhiteSpace(image) || !Path.IsPathRooted(image) || image.Contains("\""))
            throw new InvalidOperationException("找不到联盟主程序。");
        return "<QueryList><Query Id=\"0\" Path=\"Security\"><Select Path=\"Security\">" +
            "*[System[Provider[@Name='Microsoft-Windows-Security-Auditing'] and EventID=4688] " +
            "and EventData[Data[@Name='NewProcessName']=&quot;" + SecurityElement.Escape(image) +
            "&quot;]]</Select></Query></QueryList>";
    }

    static dynamic Scheduler() {
        dynamic service = Activator.CreateInstance(Type.GetTypeFromProgID("Schedule.Service", true));
        service.Connect();
        return service;
    }
    static dynamic ClientTask(dynamic folder) {
        try {
            dynamic existing = folder.GetTask(ClientTaskName);
            if (existing.Definition.RegistrationInfo.Source != TaskSource)
                throw new InvalidOperationException("同名任务属于其他程序，未替换。");
            return existing;
        } catch (FileNotFoundException) { return null; }
          catch (COMException ex) { if (ex.HResult==unchecked((int)0x80070002)) return null; throw; }
    }
    internal static bool ClientEnabled(string image) {
        string target = BoundTarget();
        if (image==null || !IsClientTarget()) return false;
        dynamic task = ClientTask(Scheduler().GetFolder("\\"));
        if (task == null || !task.Enabled) return false;
        dynamic d = task.Definition;
        return d.Triggers.Count == 1 && d.Triggers[1].Type == 0 && d.Triggers[1].Enabled &&
            d.Triggers[1].Subscription == ClientQuery(image) && d.Triggers[1].ValueQueries.Count==1 &&
            d.Triggers[1].ValueQueries[1].Name=="ClientPid" && d.Triggers[1].ValueQueries[1].Value==PidField &&
            d.Principal.RunLevel==0 && d.Principal.LogonType==3 &&
            d.Actions.Count == 1 && d.Actions[1].Arguments == ClientArgs &&
            SamePath((string)d.Actions[1].Path, target) && File.Exists(target);
    }

    static void RegisterClientTask(dynamic service, dynamic folder, bool replace, string image, Action registered) {
        dynamic task = service.NewTask(0);
        task.RegistrationInfo.Source = TaskSource;
        task.RegistrationInfo.Description = "海克斯符文助手 · 仅随英雄联盟主程序启动。在助手的「随游戏启动」中关闭。";
        task.Principal.UserId = UserSid;
        task.Principal.LogonType = 3; // current interactive user, no password
        task.Principal.RunLevel = 0;
        task.Settings.MultipleInstances = 0; // Desktop mutex handles a rapid restart
        task.Settings.ExecutionTimeLimit = "PT0S";
        task.Settings.DisallowStartIfOnBatteries = false;
        task.Settings.StopIfGoingOnBatteries = false;
        task.Settings.AllowDemandStart = false;
        dynamic trigger = task.Triggers.Create(0);
        string query = ClientQuery(image);
        trigger.Subscription = query;
        trigger.ValueQueries.Create("ClientPid", PidField);
        dynamic action = task.Actions.Create(0);
        action.Path = Executable;
        action.WorkingDirectory = Path.GetDirectoryName(Executable);
        action.Arguments = ClientArgs;
        folder.RegisterTaskDefinition(ClientTaskName, task, replace ? 4 : 2, UserSid, null, 3, null);
        registered();
        dynamic saved = ClientTask(folder);
        dynamic def = saved.Definition;
        if (!saved.Enabled || def.Triggers.Count != 1 || def.Triggers[1].Subscription != query ||
            def.Triggers[1].ValueQueries.Count != 1 || def.Triggers[1].ValueQueries[1].Value != PidField ||
            def.Principal.RunLevel != 0 || def.Principal.LogonType != 3 || def.Actions.Count != 1 ||
            !SamePath((string)def.Actions[1].Path, Executable) || def.Actions[1].Arguments != ClientArgs)
            throw new InvalidOperationException("未能核实联盟启动任务。");
    }

    // A real, short-lived child verifies that event generation is live. Only
    // query this child's PID, exact path and current time window.
    static bool HasStartEvents() {
        string file = Path.Combine(Environment.SystemDirectory, "where.exe");
        int pid;
        using (var p = Process.Start(new ProcessStartInfo(file, "where.exe") {
            UseShellExecute=false, CreateNoWindow=true, RedirectStandardOutput=true
        })) {
            pid=p.Id;
            if (!p.WaitForExit(3000)) return false;
        }
        string filter = "*[System[EventID=4688 and TimeCreated[timediff(@SystemTime) <= 15000]] " +
            "and EventData[Data[@Name='NewProcessId']='0x" + pid.ToString("x", CultureInfo.InvariantCulture) + "']]";
        for (int i=0; i<8; ++i) {
            Thread.Sleep(250);
            using (var reader = new EventLogReader(new EventLogQuery("Security", PathType.LogName, filter) { ReverseDirection=true }))
            using (var evt = reader.ReadEvent()) {
                if (evt != null && evt.Properties.Count > 5 && Convert.ToInt64(evt.Properties[4].Value) == pid &&
                    SamePath(evt.Properties[5].Value as string, file)) return true;
            }
        }
        return false;
    }

    // Compatibility only: a user who opted in on 0.1.58 can still turn it off.
    // Never enable process auditing, including during a manual repair.
    const string AuditMarker = "ClientStartAuditAdded";
    const string CreationId = "{0CCE922B-69AE-11D9-BED3-505054503030}";
    [DllImport("advapi32.dll", SetLastError=true)]
    [return: MarshalAs(UnmanagedType.U1)]
    static extern bool AuditQueryPerUserPolicy(byte[] sid, ref Guid subcategory, uint count, out IntPtr policy);
    [DllImport("advapi32.dll")] static extern void AuditFree(IntPtr policy);

    static int UserAuditFlags() {
        var sid = new SecurityIdentifier(UserSid);
        byte[] bytes = new byte[sid.BinaryLength];
        sid.GetBinaryForm(bytes,0);
        Guid id = new Guid(CreationId);
        IntPtr info;
        if (!AuditQueryPerUserPolicy(bytes, ref id, 1, out info)) {
            int error = Marshal.GetLastWin32Error();
            if (error == 2) return 0; // no per-user policy
            throw new Win32Exception(error);
        }
        try { return Marshal.ReadInt32(info,16); } finally { AuditFree(info); }
    }

    static void UndoLegacyStartEvents() {
        var info = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory,"auditpol.exe"),
            "/set /user:{" + UserSid + "} /include /subcategory:" + CreationId +
            " /success:disable");
        info.UseShellExecute=false;
        info.CreateNoWindow=true;
        using (var p = Process.Start(info)) {
            p.WaitForExit();
            if (p.ExitCode!=0) throw new Win32Exception(p.ExitCode);
        }
    }

    static void UndoOwnAuditChange() {
        using (var key = Registry.CurrentUser.OpenSubKey(PreferenceKey,true)) {
            if (key==null || !Object.Equals(key.GetValue(AuditMarker),1)) return;
            if ((UserAuditFlags() & 3)==1) UndoLegacyStartEvents();
            key.DeleteValue(AuditMarker,false);
        }
    }

    static bool NeedsAuditCleanup() {
        using (var key=Registry.CurrentUser.OpenSubKey(PreferenceKey))
            return key!=null && Object.Equals(key.GetValue(AuditMarker),1);
    }

    internal static void CheckClient(bool? request, bool repair, string image, bool recheck=false) {
        if (request == false) {
            if (BoundTarget()==null && !NeedsAuditCleanup()) {
                if (ReadCommand()==null) SaveLaunchChoice(LaunchChoice.Disabled);
                else SetEnabled(false);
            } else ConfigureClient(false,true);
            return;
        }
        if (request == true && DisabledByWindows())
            throw new InvalidOperationException("Windows 已禁用助手启动，请先在启动应用中允许。");
        if (!repair || (request != true && !WantsClient())) return;
        if (image==null) {
            if (request==true) SaveLaunchChoice(LaunchChoice.Enabled);
            return;
        }
        if (!recheck && ClientEnabled(image)) return;
        // Automatic checks are silent. Only a deliberate settings action can
        // request Windows elevation. Neither path can enable security logging.
        ConfigureClient(true, request==true || recheck);
        if (!ClientEnabled(image)) throw new InvalidOperationException("未能核实绑定，请重新检测。");
    }
    static void ConfigureClient(bool enable, bool interactive) {
        var info = new ProcessStartInfo(Executable, SetupArgument + (enable ? (interactive ? " enable " : " check ") : " disable ") + UserSid);
        info.WorkingDirectory = Path.GetDirectoryName(Executable);
        info.UseShellExecute = interactive;
        if (interactive) info.Verb = "runas";
        else info.CreateNoWindow = true;
        try {
            using (var child = Process.Start(info)) {
                child.WaitForExit();
                if (child.ExitCode == 4)
                    throw new InvalidOperationException(IsEnabled() ? "沿用旧版联动，本版未绑定" :
                        interactive ? "系统无可用的启动事件，未绑定" : "未绑定，可点重新检测核实权限");
                if (child.ExitCode != 0) throw new InvalidOperationException(
                    child.ExitCode == 3 ? "已取消，保持原有启动设置。" : "联动设置未生效，请检查启动日志。");
            }
        } catch (Win32Exception e) {
            if (e.NativeErrorCode != 1223) throw;
            throw new InvalidOperationException("已取消 Windows 管理员确认。");
        }
    }

    static void RestoreValue(RegistryKey key, string name, object value) {
        if (value == null) key.DeleteValue(name,false);
        else key.SetValue(name,value);
    }

    // All writes happen under SettingsMutex. Leave the old Run entry active
    // until the new task and its per-user selection have both been read back.
    static void ChangeClientTask(object scheduler, object taskFolder, object oldTask, string image,
                                 string previous, Action<string> log) {
        dynamic folder=taskFolder;
        string oldXml=oldTask==null ? null : (string)((dynamic)oldTask).Xml;
        bool changed=false;
        Action markChanged = delegate { changed=true; };
        using (var pref=Registry.CurrentUser.CreateSubKey(PreferenceKey)) {
            object target=pref.GetValue(ClientTarget), exit=pref.GetValue(ExitPreference),
                   launch=pref.GetValue(LaunchPreference);
            try {
                if (image!=null) {
                    RegisterClientTask(scheduler,taskFolder,oldTask!=null,image,markChanged);
                    pref.SetValue(ClientTarget,Executable);
                    if (exit==null) pref.SetValue(ExitPreference,1,RegistryValueKind.DWord);
                    SaveLaunchChoice(LaunchChoice.Enabled);
                    if (!ClientEnabled(image)) throw new InvalidOperationException("启动任务未能回读。");
                } else {
                    if (oldTask!=null) { folder.DeleteTask(ClientTaskName,0); changed=true; }
                    pref.DeleteValue(ClientTarget,false);
                    SaveLaunchChoice(LaunchChoice.Disabled);
                }
                if (previous!=null) {
                    using (var key=Registry.CurrentUser.OpenSubKey(RunKey,true)) key.DeleteValue(RunName,false);
                }
            } catch {
                try {
                    if (changed) {
                        if (oldXml==null) folder.DeleteTask(ClientTaskName,0);
                        else folder.RegisterTask(ClientTaskName,oldXml,6,UserSid,null,3,null);
                    }
                } catch (Exception ex) { log("league task rollback: " + ex.Message); }
                RestoreValue(pref,ClientTarget,target);
                RestoreValue(pref,ExitPreference,exit);
                RestoreValue(pref,LaunchPreference,launch);
                throw;
            }
        }
    }

    internal static int RunSetup(string[] args, Action<string> log) {
        try {
            if (args.Length!=3 || args[2]!=UserSid || (args[1]!="enable" && args[1]!="disable" && args[1]!="migrate" && args[1]!="check"))
                return 2;
            using(var id=WindowsIdentity.GetCurrent())
                if (!new WindowsPrincipal(id).IsInRole(WindowsBuiltInRole.Administrator)) return 4;
            bool enable = args[1]!="disable";
            bool migration = args[1]=="migrate";
            bool automatic = migration || args[1]=="check";
            string image = enable ? ClientImage() : null;
            if (enable && image==null) throw new InvalidOperationException("未找到 LeagueClient.exe。");
            if (enable && (DisabledByWindows() || (automatic && ReadLaunchChoice()==LaunchChoice.Disabled))) return 3;
            if (enable && !HasStartEvents()) {
                log("league binding: no existing client start events, unchanged");
                return 4;
            }
            using (var guard = new Mutex(false, SettingsMutex)) {
                if (!Enter(guard, 5000)) throw new IOException("启动设置忙。");
                try {
                    string previous = ReadCommand();
                    if (previous!=null && RegisteredTarget(previous)==null)
                        throw new InvalidOperationException("启动项不是助手登记的命令。");
                    if (enable && (DisabledByWindows() || (automatic && ReadLaunchChoice()==LaunchChoice.Disabled) ||
                        (migration && previous==null && BoundTarget()==null))) return 3;
                    dynamic service = Scheduler();
                    dynamic folder = service.GetFolder("\\");
                    dynamic task = ClientTask(folder);
                    if (automatic && task!=null && !task.Enabled) return 3;
                    ChangeClientTask((object)service,(object)folder,(object)task,image,previous,log);
                    if (previous!=null) {
                        try { NotifyWatcher(); }
                        catch (Exception ex) { log("league migration notification: " + ex.Message); }
                    }
                    if (!enable) UndoOwnAuditChange();
                    log("league client binding: " + (enable ? "enabled " + image : "disabled"));
                    return 0;
                } finally { guard.ReleaseMutex(); }
            }
        } catch (Exception ex) {
            log("league client setup failed: " + ex);
            return 2;
        }
    }
}
