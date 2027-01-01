using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Threading;
using Microsoft.Win32;

internal static partial class LeagueAutoStart {
    const string LinkSource = "LOLHextechAssistant.LeagueLink.v2";
    const string LinkMutex = @"Local\LOLHextechAssistant.LeagueLink.v2";
    const string LinkStop = @"Local\LOLHextechAssistant.LeagueLink.Stop.v2";
    const string LinkTarget = "LinkExecutable", LinkImage = "LinkClientImage";
    const string MainFile = "海克斯符文助手.exe", LinkFile = "海克斯助手游戏联动.exe";
    static string LinkName { get { return "LOLHextechAssistant.LeagueLink." + UserSid; } }
    static string AppDir { get {
        return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "LOLHextechAssistant", "app", FileVersionInfo.GetVersionInfo(Executable).ProductVersion);
    } }
    static string Installed { get { return Path.Combine(AppDir,MainFile); } }
    static string Helper { get { return Path.Combine(AppDir,LinkFile); } }
    static Stream EmbeddedLink() { return Assembly.GetExecutingAssembly().GetManifestResourceStream("Rune.league.link"); }
    static bool Packaged { get { using (var stream=EmbeddedLink()) return stream!=null; } }

    static string Hash(Stream stream) {
        using (var sha=SHA256.Create()) return Convert.ToBase64String(sha.ComputeHash(stream));
    }
    static string HashFile(string path) { using (var file=File.OpenRead(path)) return Hash(file); }
    static void InstallFile(Stream source,string path) {
        string hash=Hash(source);
        if (File.Exists(path) && HashFile(path)==hash) return;
        string temp=path+"."+Guid.NewGuid().ToString("N")+".tmp";
        try {
            source.Position=0;
            using (var file=new FileStream(temp,FileMode.CreateNew,FileAccess.Write,FileShare.None))
                source.CopyTo(file);
            if (HashFile(temp)!=hash) throw new IOException("本地副本校验失败。");
            if (File.Exists(path)) File.Replace(temp,path,null);
            else File.Move(temp,path);
        } finally { if (File.Exists(temp)) File.Delete(temp); }
    }
    static void InstallFiles() {
        Directory.CreateDirectory(AppDir);
        if (!SamePath(Executable,Installed)) {
            using (var source=File.OpenRead(Executable)) InstallFile(source,Installed);
        }
        using (var stream=EmbeddedLink()) InstallFile(stream,Helper);
    }
    const string ShortcutName = "海克斯助手";
    const string PreviousShortcutName = "海斗小抄";
    const string DesktopCreated = "DesktopShortcutCreated";
    const string LegacyDescription = "海克斯符文助手 · 随游戏启动设置";

    static bool OwnedShortcut(dynamic link,string description,string installed) {
        // A matching filename alone does not establish ownership. Leave customized
        // links, foreign targets and links to a newer installation untouched.
        string target=(string)link.TargetPath;
        if ((string)link.Description!=description || String.IsNullOrEmpty(target)
            || !String.IsNullOrEmpty((string)link.Arguments) || !String.IsNullOrEmpty((string)link.Hotkey)
            || (int)link.WindowStyle!=1) return false;
        string icon=(string)link.IconLocation;
        if (!String.IsNullOrEmpty(icon) && icon!=",0") return false;
        string dir=Path.GetDirectoryName(target), current=Path.GetDirectoryName(installed);
        Version prior,version;
        return SamePath(Path.GetFileName(target),MainFile)
            && SamePath(dir,(string)link.WorkingDirectory)
            && SamePath(Path.GetDirectoryName(dir),Path.GetDirectoryName(current))
            && Version.TryParse(Path.GetFileName(dir),out prior)
            && Version.TryParse(Path.GetFileName(current),out version) && prior<=version;
    }
    static void UpdateShortcut(string folder,string installed,bool desktop,bool create) {
        if (String.IsNullOrWhiteSpace(folder) || !Directory.Exists(folder)) return;
        string path=Path.Combine(folder,ShortcutName+".lnk");
        if (Directory.Exists(path)) return;
        bool exists=File.Exists(path);
        dynamic shell=null;
        if (!exists) {
            var legacyCandidates = desktop
                ? new[] { new[] { PreviousShortcutName + ".lnk", PreviousShortcutName } }
                : new[] {
                    new[] { PreviousShortcutName + ".lnk", PreviousShortcutName },
                    new[] { "海克斯符文助手.lnk", LegacyDescription }
                };
            foreach (var old in legacyCandidates) {
                string legacy=Path.Combine(folder,old[0]);
                if (!File.Exists(legacy) || (File.GetAttributes(legacy)&FileAttributes.ReparsePoint)!=0) continue;
                if (shell==null) shell=Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell",true));
                if (OwnedShortcut(shell.CreateShortcut(legacy),old[1],installed)) {
                    File.Move(legacy,path);
                    exists=true;
                    break;
                }
            }
        }
        if (!exists && !create) return;
        if (shell==null) shell=Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell",true));
        if (exists && (File.GetAttributes(path)&FileAttributes.ReparsePoint)!=0) return;
        string temp=exists ? null : Path.Combine(folder,Guid.NewGuid().ToString("N")+".lnk");
        try {
            dynamic link=shell.CreateShortcut(temp??path);
            if (exists) {
                if (!OwnedShortcut(link,ShortcutName,installed)
                    && !OwnedShortcut(link,PreviousShortcutName,installed)
                    && (desktop || !OwnedShortcut(link,LegacyDescription,installed))) return;
                if (SamePath((string)link.TargetPath,installed) && (string)link.Description==ShortcutName) return;
            }
            link.TargetPath=installed;
            link.WorkingDirectory=Path.GetDirectoryName(installed);
            link.Description=ShortcutName;
            link.Save();
            // A file created by another program in the meantime wins the name.
            if (temp!=null) File.Move(temp,path);
        } finally { if (temp!=null && File.Exists(temp)) File.Delete(temp); }
    }
    static void UpdateShortcuts(bool manual) {
        // Both entries launch the installed copy directly, independently of the login task.
        try { UpdateShortcut(Environment.GetFolderPath(Environment.SpecialFolder.Programs),Installed,false,true); }
        catch (Exception ex) { Trace.WriteLine(ex.Message); }
        try {
            string folder=Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
            using (var key=Registry.CurrentUser.CreateSubKey(PreferenceKey)) {
                // If the player removed the desktop icon, do not recreate it on updates.
                bool create=manual && key.GetValue(DesktopCreated)==null;
                UpdateShortcut(folder,Installed,true,create);
                if (create && !String.IsNullOrWhiteSpace(folder) && File.Exists(Path.Combine(folder,ShortcutName+".lnk")))
                    key.SetValue(DesktopCreated,1,RegistryValueKind.DWord);
            }
        } catch (Exception ex) { Trace.WriteLine(ex.Message); }
    }
    internal static bool OpenInstalled() {
        if (!Packaged) return false;
        using (var guard=new Mutex(false,SettingsMutex)) {
            if (!Enter(guard,10000)) throw new IOException("另一份助手正在更新。");
            try {
                if (NewerInstalled()) return false;
                if (SamePath(Executable,Installed)) {
                    UpdateShortcuts(true);
                    return false;
                }
                InstallFiles();
            } finally { guard.ReleaseMutex(); }
        }
        using (var p=Process.Start(new ProcessStartInfo(Installed) { WorkingDirectory=AppDir, UseShellExecute=false }))
            return p!=null;
    }
    static string LinkPath() {
        using (var key=Registry.CurrentUser.OpenSubKey(PreferenceKey))
            return key==null ? null : key.GetValue(LinkTarget) as string;
    }
    internal static string[] ProtectedLinkAppDirs() {
        var dirs = new System.Collections.Generic.List<string>();
        Action<string> addParent = delegate(string filePath) {
            if (String.IsNullOrWhiteSpace(filePath) || !Path.IsPathRooted(filePath)) return;
            try {
                string parent = Path.GetDirectoryName(Path.GetFullPath(filePath));
                if (!String.IsNullOrWhiteSpace(parent)) dirs.Add(parent);
            } catch (Exception) { }
        };
        try { addParent(LinkPath()); } catch (Exception) { }
        try {
            dynamic folder = Scheduler().GetFolder("\\");
            dynamic task = LoginTask(folder);
            if (task != null) {
                dynamic d = task.Definition;
                if ((int)d.Actions.Count >= 1 && (int)d.Actions[1].Type == 0)
                    addParent((string)d.Actions[1].Path);
            }
        } catch (Exception) { }
        try {
            dynamic shell = null;
            foreach (string folder in new[] {
                Environment.GetFolderPath(Environment.SpecialFolder.Programs),
                Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory)
            }) {
                if (String.IsNullOrWhiteSpace(folder) || !Directory.Exists(folder)) continue;
                foreach (string name in new[] { ShortcutName + ".lnk", PreviousShortcutName + ".lnk", "海克斯符文助手.lnk" }) {
                    string lnkPath = Path.Combine(folder, name);
                    if (!File.Exists(lnkPath)) continue;
                    try {
                        if ((File.GetAttributes(lnkPath) & FileAttributes.ReparsePoint) != 0) continue;
                        if (shell == null) shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell", true));
                        dynamic link = shell.CreateShortcut(lnkPath);
                        addParent((string)link.TargetPath);
                    } catch (Exception) { }
                }
            }
        } catch (Exception) { }
        return dirs.ToArray();
    }
    internal static Version LinkedVersion() {
        string path=LinkPath();
        if (String.IsNullOrEmpty(path) || !Path.IsPathRooted(path)) return null;
        string app=Path.Combine(Path.GetDirectoryName(path),MainFile);
        Version linked;
        return File.Exists(app) && Version.TryParse(FileVersionInfo.GetVersionInfo(app).ProductVersion,out linked) ? linked : null;
    }
    static bool NewerInstalled() {
        Version old=LinkedVersion(), current;
        return old!=null && Version.TryParse(FileVersionInfo.GetVersionInfo(Executable).ProductVersion,out current) && old>current;
    }
    static dynamic LoginTask(dynamic folder) {
        try {
            dynamic task=folder.GetTask(LinkName);
            if ((string)task.Definition.RegistrationInfo.Source!=LinkSource)
                throw new InvalidOperationException("同名启动项属于其他程序，未替换。");
            return task;
        } catch (FileNotFoundException) { return null; }
          catch (COMException ex) { if (ex.HResult==unchecked((int)0x80070002)) return null; throw; }
    }
    static bool ActiveLogin(dynamic task) {
        if (task==null || !(bool)task.Enabled) return false;
        dynamic d=task.Definition;
        return (int)d.Triggers.Count==1 && (int)d.Triggers[1].Type==9 && (bool)d.Triggers[1].Enabled;
    }
    static bool ValidAction(dynamic task,string path) {
        dynamic d=task.Definition;
        return (int)d.Actions.Count==1 && (int)d.Actions[1].Type==0
            && SamePath((string)d.Actions[1].Path,path) && String.IsNullOrEmpty((string)d.Actions[1].Arguments)
            && (int)d.Principal.RunLevel==0 && (int)d.Principal.LogonType==3;
    }
    internal static bool IsOwnedHelperPath(string path,string currentHelper) {
        if (String.IsNullOrEmpty(path) || String.IsNullOrEmpty(currentHelper)
            || !Path.IsPathRooted(path) || !Path.IsPathRooted(currentHelper)) return false;
        string dir=Path.GetDirectoryName(path), current=Path.GetDirectoryName(currentHelper);
        if (String.IsNullOrEmpty(dir) || String.IsNullOrEmpty(current)) return false;
        Version prior,version;
        return SamePath(Path.GetFileName(path),LinkFile)
            && SamePath(Path.GetDirectoryName(dir),Path.GetDirectoryName(current))
            && Version.TryParse(Path.GetFileName(dir),out prior)
            && Version.TryParse(Path.GetFileName(current),out version) && prior<=version;
    }
    static bool OwnedHelperAction(dynamic task) {
        dynamic d=task.Definition;
        if ((int)d.Actions.Count!=1 || (int)d.Actions[1].Type!=0
            || !String.IsNullOrEmpty((string)d.Actions[1].Arguments)
            || (int)d.Principal.RunLevel!=0 || (int)d.Principal.LogonType!=3) return false;
        return IsOwnedHelperPath((string)d.Actions[1].Path,Helper);
    }
    static void RegisterLogin(dynamic service,dynamic folder,bool replace) {
        dynamic d=service.NewTask(0);
        d.RegistrationInfo.Source=LinkSource;
        d.RegistrationInfo.Description="海克斯助手 · 登录后等待英雄联盟，可在助手「随游戏启动」中关闭。";
        d.Principal.UserId=UserSid;
        d.Principal.LogonType=3;
        d.Principal.RunLevel=0;
        d.Settings.MultipleInstances=2;
        d.Settings.DisallowStartIfOnBatteries=false;
        d.Settings.StopIfGoingOnBatteries=false;
        d.Settings.AllowDemandStart=true;
        d.Settings.ExecutionTimeLimit="PT0S";
        d.Settings.RestartInterval="PT1M";
        d.Settings.RestartCount=3;
        dynamic trigger=d.Triggers.Create(9);
        trigger.UserId=UserSid;
        dynamic action=d.Actions.Create(0);
        action.Path=Helper;
        action.WorkingDirectory=AppDir;
        folder.RegisterTaskDefinition(LinkName,d,replace?4:2,UserSid,null,3,null);
    }
    static void StopHelper() {
        try { using (var stop=EventWaitHandle.OpenExisting(LinkStop)) stop.Set(); }
        catch (WaitHandleCannotBeOpenedException) { }
        if (!SpinWait.SpinUntil(delegate {return !MutexExists(LinkMutex);},3000))
            throw new InvalidOperationException("联动程序仍在退出，请稍后重试。");
    }
    static void RetireOldLink(dynamic folder) {
        string command=ReadCommand();
        if (RegisteredTarget(command)!=null) {
            using (var key=Registry.CurrentUser.OpenSubKey(RunKey,true)) {
                if (key!=null && Object.Equals(key.GetValue(RunName),command)) key.DeleteValue(RunName,false);
            }
            NotifyWatcher();
        }
        if (BoundTarget()!=null) {
            if (ClientTask(folder)!=null) folder.DeleteTask(ClientTaskName,0);
            using (var key=Registry.CurrentUser.CreateSubKey(PreferenceKey)) key.DeleteValue(ClientTarget,false);
        }
    }
    internal static bool LinkedTarget() {
        if (!Packaged || !SamePath(Executable,Installed) || !SamePath(LinkPath(),Helper)
            || ReadLaunchChoice()!=LaunchChoice.Enabled) return false;
        dynamic task=LoginTask(Scheduler().GetFolder("\\"));
        return ActiveLogin(task) && ValidAction(task,Helper);
    }
    internal sealed class LinkState {
        internal bool Enabled, Repair;
        internal string Text;
        internal LinkState(string text,bool enabled=true,bool repair=false) { Text=text; Enabled=enabled; Repair=repair; }
    }
    internal static string PublishLink() {
        if (ReadLaunchChoice()==LaunchChoice.Disabled) return "已关闭";
        if (LinkPath()==null && !IsEnabled() && BoundTarget()==null) return "未登记";
        var state=SyncLink(null,ClientImage());
        return state.Text;
    }
    internal static LinkState SyncLink(bool? request,string image) {
        if (!Packaged) return new LinkState("仅正式单文件版支持联动",false);
        using (var guard=new Mutex(false,SettingsMutex)) {
            if (!Enter(guard,10000)) throw new IOException("启动设置正在更新。");
            try { return ChangeLink(request,image); }
            finally { guard.ReleaseMutex(); }
        }
    }
    static LinkState ChangeLink(bool? request,string image) {
        if (NewerInstalled()) return new LinkState("请从开始菜单打开新版助手",false);
        if (request==null && ReadLaunchChoice()==LaunchChoice.Disabled) return new LinkState("已关闭",false);
        if (request==false) {
            SaveLaunchChoice(LaunchChoice.Disabled);
            StopHelper();
        }
        dynamic service=Scheduler(), folder=service.GetFolder("\\");
        dynamic old=LoginTask(folder);
        string previous=LinkPath();
        if (request==false) {
            if (old!=null) folder.DeleteTask(LinkName,0);
            RetireOldLink(folder);
            return new LinkState("已关闭",false);
        }
        // A previously registered task disappearing is different from a first install.
        // Only a positive click on 恢复联动 (or the switch) may undo that decision.
        if (request!=true) {
            if ((previous==null && DisabledByWindows()) || (old!=null && !ActiveLogin(old)))
                return new LinkState("启动项已被系统禁用",true,true);
            if (old==null && (previous!=null || (ReadLaunchChoice()==LaunchChoice.Enabled && !IsEnabled() && BoundTarget()==null)))
                return new LinkState("启动项已被移除",true,true);
            if (old!=null && !ValidAction(old,previous) && !OwnedHelperAction(old)) return new LinkState("启动项已变更",true,true);
            if (previous==null && BoundTarget()!=null) {
                dynamic legacy=ClientTask(folder);
                if (legacy==null || !(bool)legacy.Enabled) return new LinkState("旧启动项已停用",true,true);
            }
        }
        bool change=old==null || !SamePath(previous,Helper) || !ValidAction(old,Helper) || request==true;
        if (change || !File.Exists(Helper)) InstallFiles();
        string xml=old==null ? null : (string)old.Xml;
        using (var key=Registry.CurrentUser.CreateSubKey(PreferenceKey)) {
            object launch=key.GetValue(LaunchPreference), priorImage=key.GetValue(LinkImage);
            bool registered=false;
            try {
                if (change) {
                    RegisterLogin(service,folder,old!=null);
                    registered=true;
                }
                dynamic task=LoginTask(folder);
                if (!ActiveLogin(task) || !ValidAction(task,Helper))
                    throw new InvalidOperationException("登录任务校验失败。");
                if (!SamePath(previous,Helper)) StopHelper();
                key.SetValue(LinkTarget,Helper);
                if (!String.IsNullOrEmpty(image)) key.SetValue(LinkImage,image);
                SaveLaunchChoice(LaunchChoice.Enabled);
                if (!MutexExists(LinkMutex)) {
                    task.Run(null);
                    if (!SpinWait.SpinUntil(delegate {return MutexExists(LinkMutex);},5000))
                        throw new InvalidOperationException("联动程序未启动，请检查系统启动项。");
                }
                RetireOldLink(folder);
            } catch {
                RestoreValue(key,LinkTarget,previous);
                RestoreValue(key,LinkImage,priorImage);
                RestoreValue(key,LaunchPreference,launch);
                if (registered) {
                    if (xml==null) folder.DeleteTask(LinkName,0);
                    else {
                        folder.RegisterTask(LinkName,xml,6,UserSid,null,3,null);
                        if (previous!=null && ActiveLogin(old) && ValidAction(old,previous) && !MutexExists(LinkMutex))
                            LoginTask(folder).Run(null);
                    }
                }
                throw;
            }
        }
        if (change) UpdateShortcuts(false);
        return new LinkState(image==null ? "联动运行中，等待识别联盟" : "联动运行中");
    }
}
