using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows.Media;
using System.Windows.Media.Imaging;

// Only plain player-facing records cross the process boundary. The game
// snapshot resolver and the HUD's route calculations remain the source of truth.
internal sealed class RuneEntry {
    public int Id { get; set; }
    public string Name { get; set; }
    public string Title { get; set; }
    public string Tier { get; set; }
    public string Alias { get; set; }
    public string[] Roles { get; set; }
    public string[] Tags { get; set; }
    public string[] Keywords { get; set; }
    public string Description { get; set; }
    public int Rank { get; set; }
    public int Games { get; set; }
    public double Wr { get; set; }
    public string IconPath { get; internal set; }
    public string SplashPath { get; private set; }

    public RuneEntry() {
        Name = Title = Tier = Alias = Description = IconPath = SplashPath = "";
        Roles = Tags = Keywords = new string[0];
    }

    internal void AttachAssets(string assets, string kind) {
        IconPath = Path.Combine(assets, kind, Id + ".png");
        if (kind == "hero") SplashPath = Path.Combine(assets, "splash", Id + ".jpg");
    }

    internal RuneEntry[] PopularHeroes = new RuneEntry[0];
    // The UI only attaches a frozen image. Limit image decoding so quickly
    // moving the scrollbar doesn't start a disk worker for every visible item.
    static readonly TaskScheduler decoder = new ConcurrentExclusiveSchedulerPair(TaskScheduler.Default,2).ConcurrentScheduler;
    volatile ImageSource icon;
    Task<ImageSource> decoding;
    // Warm-up queues a few entries before publishing the catalog, after
    // which the UI thread is the only caller. No view waits on this task.
    internal void QueueIcon(){
        if (decoding==null) decoding=Task.Factory.StartNew(()=>Icon, CancellationToken.None, TaskCreationOptions.None, decoder);
    }
    internal void BindIcon(System.Windows.Controls.Image target) {
        target.Tag=this;
        target.Source=icon;
        if (target.Source!=null || String.IsNullOrEmpty(IconPath)) return;
        QueueIcon();
        if (decoding.Status==TaskStatus.RanToCompletion) { target.Source=decoding.Result;return; }
        var dispatcher=target.Dispatcher;
        decoding.ContinueWith(loaded=>{
            if (loaded.IsFaulted) { Program.Log("icon: "+loaded.Exception.GetBaseException().Message);return; }
            if (loaded.Result!=null && !dispatcher.HasShutdownStarted)
                dispatcher.BeginInvoke(System.Windows.Threading.DispatcherPriority.Background,new Action(delegate {
                    if (target.Tag==this) target.Source=loaded.Result;
                }));
        },TaskScheduler.Default);
    }
    public ImageSource Icon {
        get {
            if (icon != null || String.IsNullOrEmpty(IconPath)) return icon;
            try {
                using (var file = File.OpenRead(IconPath)) {
                    var bitmap = new BitmapImage();
                    bitmap.BeginInit();
                    bitmap.CacheOption = BitmapCacheOption.OnLoad;
                    bitmap.StreamSource = file;
                    bitmap.DecodePixelWidth = 80;
                    bitmap.EndInit();
                    bitmap.Freeze();
                    icon = bitmap;
                }
            } catch (IOException) { }
              catch (UnauthorizedAccessException) { }
              catch (NotSupportedException) { }
              catch (FormatException) { }
            return icon;
        }
    }
}

internal sealed class RuneBuild {
    public string Id { get; set; }
    public int HeroId { get; set; }
    public string Title { get; set; }
    public string How { get; set; }
    public string Credit { get; set; }
    public string Author {
        get { return (Credit ?? "").TrimStart('@', '＠'); }
        set { Credit = String.IsNullOrEmpty(value) ? "" : "@" + value.TrimStart('@', '＠'); }
    }
    public bool IsStats { get; set; }
    public bool Archived { get; set; }
    public string Warning { get; set; }
    public int[] Core { get; set; }
    public int[] Backup { get; set; }
    public int[] Items { get; set; }
    public int[] Alternatives { get; set; }

    public RuneBuild() {
        Id = Title = How = Credit = Warning = "";
        Core = Backup = Items = Alternatives = new int[0];
    }
}

internal sealed class RunePair {
    public int Games { get; set; }
    public double Wr { get; set; }
    public bool Low { get; set; }
}

internal sealed class RuneLibraryData {
    public string Revision { get; private set; }
    public string Patch { get; private set; }
    public string Snapshot { get; private set; }
    public int Sequence { get; private set; }
    public int Threshold { get; private set; }
    public int ValidMatches { get; private set; }
    public Dictionary<int, RuneEntry> Heroes { get; private set; }
    public Dictionary<int, RuneEntry> Runes { get; private set; }
    public Dictionary<int, RuneEntry> Items { get; private set; }
    public List<RuneBuild> Routes { get; private set; }
    readonly Dictionary<int, RuneEntry> historical;
    readonly Dictionary<long, RunePair> pairs;

    sealed class Projection {
        public string Revision { get; set; }
        public string AssetRevision { get; set; }
        public Dictionary<string,int[]> AssetIds { get; set; }
        public string Patch { get; set; }
        public string Snapshot { get; set; }
        public int Sequence { get; set; }
        public int Threshold { get; set; }
        public int ValidMatches { get; set; }
        public RuneEntry[] Heroes { get; set; }
        public RuneEntry[] Runes { get; set; }
        public RuneEntry[] Items { get; set; }
        public RuneEntry[] Historical { get; set; }
        public List<RuneBuild> Routes { get; set; }
        public string PairBuffer { get; set; }
    }

    static Dictionary<int, RuneEntry> Index(string assets, string kind, RuneEntry[] entries) {
        var index = new Dictionary<int, RuneEntry>(entries.Length);
        foreach (var entry in entries) {
            entry.AttachAssets(assets, kind);
            index.Add(entry.Id, entry);
        }
        return index;
    }

    static long PairKey(int hero, int rune) { return ((long)hero << 32) | (uint)rune; }

    static void UseDownloadedIcons(string root, string kind, Dictionary<int,RuneEntry> index,
                                   Dictionary<string,int[]> icons) {
        int[] ids;
        if (icons == null || !icons.TryGetValue(kind, out ids)) return;
        foreach (int id in ids) {
            RuneEntry entry;
            if (!index.TryGetValue(id, out entry) || id < 1) continue;
            string path = Path.Combine(root, kind, id + ".png");
            if (File.Exists(path)) entry.IconPath = path;
        }
    }

    RuneLibraryData(string bundle, Projection data, string cache = null) {
        string assets = Path.Combine(bundle, @"dist\assets");
        Revision = data.Revision;
        Patch = data.Patch;
        Snapshot = data.Snapshot;
        Sequence = data.Sequence;
        Threshold = data.Threshold;
        ValidMatches = data.ValidMatches;
        Heroes = Index(assets, "hero", data.Heroes);
        Runes = Index(assets, "aug", data.Runes);
        Items = Index(assets, "item", data.Items);
        historical = Index(assets, "aug", data.Historical);
        if (cache != null && data.AssetRevision != null &&
                System.Text.RegularExpressions.Regex.IsMatch(data.AssetRevision, @"\A[a-f0-9]{64}\z")) {
            string root = Path.Combine(cache, "versions", data.AssetRevision, "assets");
            UseDownloadedIcons(root, "champ", Heroes, data.AssetIds);
            UseDownloadedIcons(root, "aug", Runes, data.AssetIds);
            UseDownloadedIcons(root, "item", Items, data.AssetIds);
        }
        Routes = data.Routes;
        // library_export.desktop_index writes three Int32s, a Double and a byte.
        byte[] buffer = Convert.FromBase64String(data.PairBuffer);
        const int rowSize = 21;
        if (buffer.Length % rowSize != 0) throw new InvalidDataException("数据库胜率表不完整");
        pairs = new Dictionary<long, RunePair>(buffer.Length / rowSize);
        using (var reader = new BinaryReader(new MemoryStream(buffer, false))) {
            for (int i = 0; i < buffer.Length; i += rowSize) {
                long key = PairKey(reader.ReadInt32(), reader.ReadInt32());
                pairs.Add(key, new RunePair { Games = reader.ReadInt32(), Wr = reader.ReadDouble(), Low = reader.ReadBoolean() });
            }
        }
        // Popularity is a fraction of each champion's games, not a raw count.
        // This catalog is built once per snapshot away from the UI thread.
        foreach (var rune in Runes.Values)
            rune.PopularHeroes=Heroes.Values.Select(h=>new {hero=h,pair=Pair(h.Id,rune.Id)})
                .Where(x=>x.pair!=null && !x.pair.Low && x.hero.Games>0)
                .OrderByDescending(x=>(double)x.pair.Games/x.hero.Games).Take(5).Select(x=>x.hero).ToArray();
    }

    public RunePair Pair(int heroId, int runeId) {
        RunePair result;
        pairs.TryGetValue(PairKey(heroId, runeId), out result);
        return result;
    }

    public RuneEntry Rune(int id) {
        RuneEntry result;
        if (!Runes.TryGetValue(id, out result)) historical.TryGetValue(id, out result);
        return result;
    }

    // Never launch a worker to check freshness. Snapshot pointers are swapped
    // atomically and only a changed pointer requires another validation pass.
    public static string CurrentKey(string bundle, string profile) {
        string cache = Path.Combine(profile, "data-updates-v2");
        var key = new StringBuilder(bundle).Append('|').Append(cache);
        foreach (string name in new[] { "active.json", "previous.json" }) {
            key.Append('|');
            try {
                var pointer = new FileInfo(Path.Combine(cache, name));
                if (pointer.Exists) key.Append(pointer.LastWriteTimeUtc.Ticks).Append('/').Append(pointer.Length);
            } catch (IOException) { }
              catch (UnauthorizedAccessException) { }
        }
        return key.ToString();
    }

    // Run off the UI thread on first opening the library. No web view, remote
    // data request, personal file writes or long-running service is involved.
    public static RuneLibraryData Load(string bundle, string profile) {
        var parser = new JavaScriptSerializer { MaxJsonLength = 8 * 1024 * 1024 };
        string embedded = Path.Combine(bundle, @"mvp\data\library-desktop.json");
        string cache = Path.Combine(profile, "data-updates-v2");
        // If either pointer exists, let the same validator as the HUD resolve it.
        if (!File.Exists(Path.Combine(cache, "active.json")) && !File.Exists(Path.Combine(cache, "previous.json"))
                && File.Exists(embedded)) {
            return new RuneLibraryData(bundle, parser.Deserialize<Projection>(File.ReadAllText(embedded, Encoding.UTF8)));
        }
        string runtime = Path.Combine(bundle, @"runtime\python\python.exe");
        string script = Path.Combine(bundle, @"mvp\vision\library_export.py");
        var info = new ProcessStartInfo(runtime, "-I -B -X utf8 \"" + script + "\"") {
            WorkingDirectory = bundle, UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardOutput = true, StandardOutputEncoding = Encoding.UTF8,
            RedirectStandardError = true, StandardErrorEncoding = Encoding.UTF8
        };
        info.EnvironmentVariables["LOL_PROBE"] = profile;
        info.EnvironmentVariables["LOL_LIBRARY_DESKTOP"] = "2";
        using (var child = Process.Start(info)) {
            var output = child.StandardOutput.ReadToEndAsync();
            var error = child.StandardError.ReadToEndAsync();
            if (!child.WaitForExit(15000)) {
                try { child.Kill(); } catch (InvalidOperationException) { }
                throw new TimeoutException("本地数据库读取超时");
            }
            if (child.ExitCode != 0)
                throw new InvalidDataException("本地数据库读取失败", new InvalidDataException(error.Result));
            return new RuneLibraryData(bundle, parser.Deserialize<Projection>(output.Result), cache);
        }
    }
}
