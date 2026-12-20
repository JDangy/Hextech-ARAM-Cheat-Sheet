using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;

// Unauthenticated, read-only check. Never use browser cookies or ask for a token.
// GitHub restricts repository stargazer lists. Match the supplied user's public
// stars instead. Absence from that list is not proof of an unstar.
internal static class GitHubStars {
    static readonly string Repository = new Uri(LeagueSkin.ProjectUrl).AbsolutePath.Trim('/');
    internal static string Normalize(string raw) {
        string name = (raw ?? "").Trim();
        if (name.StartsWith("@")) name = name.Substring(1);
        return name.Length <= 39 && Regex.IsMatch(name, @"\A[a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)*\z") ? name : "";
    }

    static string Get(string url) {
        var request = (HttpWebRequest)WebRequest.Create(url);
        request.UserAgent = "HextechRuneAssistant";
        request.Accept = "application/vnd.github+json";
        request.AllowAutoRedirect = false;
        // Older .NET Framework launchers may default to TLS 1.0 only.
        if ((int)ServicePointManager.SecurityProtocol != 0)
            ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
        request.Timeout = request.ReadWriteTimeout = 5000;
        request.AutomaticDecompression = DecompressionMethods.GZip | DecompressionMethods.Deflate;
        request.CachePolicy = new System.Net.Cache.RequestCachePolicy(System.Net.Cache.RequestCacheLevel.NoCacheNoStore);
        using (var response = (HttpWebResponse)request.GetResponse())
        using (var reader = new StreamReader(response.GetResponseStream())) {
            if (response.StatusCode != HttpStatusCode.OK) throw new InvalidDataException();
            var buffer = new char[8192];
            var text = new System.Text.StringBuilder();
            int n;
            while ((n = reader.Read(buffer, 0, buffer.Length)) != 0) {
                if (text.Length + n > 2097152) throw new InvalidDataException();
                text.Append(buffer, 0, n);
            }
            return text.ToString();
        }
    }
    internal static string Lookup(string login) {
        if (Normalize(login) == "") return "invalid";
        try { Get("https://api.github.com/repos/" + Repository); }
        catch (WebException e) { return Failure(e, "private"); }
        catch (Exception) { return "error"; }
        return Check(login, Get);
    }
    static string Failure(WebException error, string missing) {
        using (var response = error.Response as HttpWebResponse) {
            if (response == null) return "error";
            if (response.StatusCode == HttpStatusCode.NotFound) return missing;
            if (response.StatusCode == HttpStatusCode.Forbidden || (int)response.StatusCode == 429) return "limited";
            return "error";
        }
    }
    sealed class RepositoryEntry { public string full_name { get; set; } }
    internal static string Check(string login, Func<string,string> get) {
        login = Normalize(login);
        if (login == "") return "invalid";
        var parser = new JavaScriptSerializer();
        try {
            string path = "https://api.github.com/users/" + login + "/starred?sort=created&direction=desc&per_page=100&page=";
            for (int i = 1; i <= 3; i++) {
                var entries = parser.Deserialize<RepositoryEntry[]>(get(path + i));
                if (entries == null || entries.Length > 100) return "error";
                foreach (var entry in entries) {
                    if (entry == null || String.IsNullOrEmpty(entry.full_name)) return "error";
                    if (String.Equals(entry.full_name, Repository, StringComparison.OrdinalIgnoreCase)) return "yes";
                }
                if (entries.Length < 100) return "unknown";
            }
            return "partial";
        } catch (WebException e) { return Failure(e, "missing"); }
        catch (Exception) { return "error"; }
    }
}

internal sealed partial class LeagueSkin {
    static string StarFile { get { return Path.Combine(Program.Profile, "github-name.txt"); } }
    bool expectStarReturn, starBusy;
    string savedLogin = "";
    int starRevision;
    TextBox StarInput { get { return (TextBox)Element("StarName"); } }

    void InitializeStars() {
        try {
            var file = new FileInfo(StarFile);
            if (file.Exists && file.Length <= 64) savedLogin = GitHubStars.Normalize(File.ReadAllText(file.FullName));
        } catch (IOException) { } catch (UnauthorizedAccessException) { }
        StarInput.Text = savedLogin;
        SetStarResult("ready");
        VisibleIf("ForgetStar", savedLogin != "");
        var open = Button("StarGitHub");
        open.Click += delegate {
            VisibleIf("StarPanel", true);
            expectStarReturn = true;
            if (!starBusy) SetStarResult("ready");
            try {
                Process.Start(new ProcessStartInfo(ProjectUrl) { UseShellExecute = true });
            } catch (Win32Exception) {
                expectStarReturn = false;
                SetStarResult("browser");
            }
        };
        Button("CloseStar").Click += delegate { CloseStarPanel(); };
        Button("SyncStar").Click += delegate { SyncStar(); };
        Button("ForgetStar").Click += delegate {
            try { File.Delete(StarFile); }
            catch (IOException) { SetStarResult("storage"); return; }
            catch (UnauthorizedAccessException) { SetStarResult("storage"); return; }
            savedLogin = "";
            StarInput.Clear();
            VisibleIf("ForgetStar", false);
            SetStarResult("ready");
        };
        StarInput.TextChanged += delegate { starRevision++; SetStarResult("ready"); };
        StarInput.KeyDown += delegate(object sender, KeyEventArgs e) {
            if (e.Key == Key.Enter) { e.Handled = true; SyncStar(); }
        };
        View.PreviewKeyDown += delegate(object sender, KeyEventArgs e) {
            if (e.Key == Key.Escape && Element("StarPanel").IsVisible) {
                e.Handled = true;
                CloseStarPanel();
                open.Focus();
            }
        };
        View.PreviewMouseDown += delegate {
            var panel = Element("StarPanel");
            if (panel.IsVisible && !panel.IsMouseOver && !open.IsMouseOver) CloseStarPanel();
        };
    }
    void CloseStarPanel() {
        expectStarReturn = false;
        VisibleIf("StarPanel", false);
    }
    internal void OnStarReturn() {
        if (!expectStarReturn) return;
        expectStarReturn = false;
        if (savedLogin != "" && savedLogin == GitHubStars.Normalize(StarInput.Text)) SyncStar();
        else StarInput.Focus();
    }
    async void SyncStar() {
        if (starBusy) return;
        expectStarReturn = false;
        string login = GitHubStars.Normalize(StarInput.Text);
        if (login == "") { SetStarResult("invalid"); return; }
        if (login != savedLogin) {
            try {
                Directory.CreateDirectory(Program.Profile);
                File.WriteAllText(StarFile, login);
                savedLogin = login;
                VisibleIf("ForgetStar", true);
            } catch (IOException) { SetStarResult("storage"); return; }
            catch (UnauthorizedAccessException) { SetStarResult("storage"); return; }
        }
        int revision = starRevision;
        starBusy = true;
        Button("SyncStar").IsEnabled = false;
        SetStarResult("busy");
        try {
            var status = await Task.Run(() => GitHubStars.Lookup(login));
            if (revision == starRevision) SetStarResult(status);
        } finally {
            starBusy = false;
            Button("SyncStar").IsEnabled = true;
        }
    }
    void SetStarResult(string status) {
        bool yes = status == "yes";
        Text("StarLabel").Text = yes ? "Starred" : "Star on GitHub";
        ((System.Windows.Shapes.Path)Element("StarGlyph")).Fill = Brush(yes ? "#EACC87" : "#00EACC87");
        Button("StarGitHub").ToolTip = yes ? "@" + savedLogin + " 已点亮 Star，点击打开仓库" : "打开 GitHub 仓库，点 Star 后回到助手同步";
        string message;
        switch (status) {
            case "ready": message = ""; break;
            case "busy": message = "正在查询 GitHub 公开记录…"; break;
            case "yes": message = "已确认 @" + savedLogin + " 的 Star，感谢支持！"; break;
            case "unknown": message = "暂未查到公开的 Star 记录，请核对用户名或稍后重试。"; break;
            case "partial": message = "最近 300 条公开记录中未查到此仓库。"; break;
            case "private": message = "仓库暂时无法公开访问，无法确认 Star。"; break;
            case "invalid": message = "请填写 GitHub 用户名，无需邮箱或密码。"; break;
            case "missing": message = "未找到这个 GitHub 用户，请核对用户名。"; break;
            case "limited": message = "GitHub 暂时限制了查询，请稍后重试。"; break;
            case "storage": message = "无法保存或清除用户名，请检查本机文件权限。"; break;
            case "browser": message = "无法打开仓库，请检查默认浏览器设置。"; break;
            default: message = "暂时无法从 GitHub 获取记录，请稍后重试。"; break;
        }
        Text("StarResult").Text = message;
        VisibleIf("StarResult", message != "");
    }
}
